"""Read-only SQL, in the shape of AI QRT's execute_sql tool.

The statement is checked before it is sent. PostgreSQL is opened read-only.
The connection string stays in Settings under SUPABASE_DB_URL. It is not a
tool argument, and it is stripped from any error text.
"""

from __future__ import annotations

import re

_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|MERGE|"
    r"GRANT|REVOKE|EXEC|EXECUTE|CALL|INTO\s+OUTFILE|LOAD\s+DATA|"
    r"SET\s|BEGIN|COMMIT|ROLLBACK|SAVEPOINT)\b",
    re.IGNORECASE,
)


def validate_sql(sql: str) -> tuple[bool, str | None]:
    stripped = (sql or "").strip().rstrip(";").strip()
    if not stripped:
        return False, "SQL query is empty."
    if ";" in stripped:
        return False, "Send one statement. A second statement is refused."
    match = _FORBIDDEN.search(stripped)
    if match:
        return False, f"Write/modify operation not allowed: '{match.group()}' detected."
    return True, None


def run_query(connection_string: str, sql: str, max_rows: int = 10) -> dict:
    ok, error = validate_sql(sql)
    if not ok:
        return {"ok": False, "output": error}
    if max_rows < 1 or max_rows > 1000:
        return {"ok": False, "output": "max_rows must be between 1 and 1000."}
    try:
        columns, rows, has_more = _postgres(connection_string, sql.strip().rstrip(";").strip(), max_rows)
    except Exception as exc:
        return {"ok": False, "output": "Query execution failed: " + _hide(str(exc), connection_string)}
    return {"ok": True, "output": _table(columns, rows, has_more)}


def _postgres(connection_string: str, sql: str, max_rows: int):
    try:
        import psycopg
    except ImportError:
        raise RuntimeError("psycopg is not installed, so the Supabase query cannot run.")
    with psycopg.connect(connection_string, autocommit=True, connect_timeout=15) as conn:
        conn.read_only = True
        with conn.cursor() as cursor:
            cursor.execute(sql)
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            rows = cursor.fetchmany(max_rows)
            has_more = cursor.fetchone() is not None
            return columns, rows, has_more


def _table(columns: list, rows: list, has_more: bool) -> str:
    if not columns:
        return "Query executed successfully. No result set returned."
    if not rows:
        return f"Query returned 0 rows.\n\nColumns: {', '.join(columns)}"
    header = "| " + " | ".join(columns) + " |"
    separator = "| " + " | ".join("---" for _ in columns) + " |"
    body = []
    for row in rows:
        cells = []
        for value in row:
            text = "NULL" if value is None else str(value)
            if len(text) > 180:
                text = text[:180] + "…"
            cells.append(text.replace("|", "\\|").replace("\n", " "))
        body.append("| " + " | ".join(cells) + " |")
    note = f"\n\nShowing {len(rows)} row(s)."
    if has_more:
        note = f"\n\nShowing {len(rows)} row(s). More rows matched. Narrow the query or raise max_rows."
    return "\n".join([header, separator, *body]) + note


def _hide(text: str, secret: str) -> str:
    if secret:
        text = text.replace(secret, "[redacted]")
    return text[:1500]
