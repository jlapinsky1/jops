"""Inbound webhooks. A sender POSTs an event; JOPS starts a session with the chosen agent.

The token is returned once, stored only as a SHA-256 hash, and never included in the console snapshot.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import uuid
from datetime import datetime, timezone

from fleet.console import create_chat_session, post_session_message
from fleet.core import Fleet
from fleet.vault import redact, user_variables

_NAME_LIMIT = 80
_BODY_LIMIT = 64 * 1024
_MESSAGE_LIMIT = 8000
_EXPR = re.compile(r"\{\{\s*(.*?)\s*\}\}", re.DOTALL)
_PATH = re.compile(
    r"^(payload|webhook)((?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*)(?:\s*\|\s*json)?$"
)
_SEG = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")
_MISSING = object()


def create_webhook(fleet: Fleet, name: str, agent_id: str, instructions: str = "") -> dict:
    cleaned = _name(name)
    _require_agent(fleet, agent_id)
    token = secrets.token_urlsafe(32)
    hook_id = str(uuid.uuid4())
    created = _now()
    with fleet._conn() as conn:
        conn.execute(
            "INSERT INTO webhooks(id, name, agent_id, enabled, instructions, token_hash, created_at) VALUES(?, ?, ?, 0, ?, ?, ?)",
            (hook_id, cleaned, agent_id, (instructions or "").strip(), _hash(token), created),
        )
    return {"webhook": _public(hook_id, cleaned, agent_id, False, (instructions or "").strip(), created), "token": token, "path": _path(hook_id)}


def update_webhook(fleet: Fleet, hook_id: str, fields: dict) -> dict:
    row = _row(fleet, hook_id)
    if not row:
        raise ValueError("That webhook does not exist.")
    name = row["name"]
    agent_id = row["agent_id"]
    enabled = bool(row["enabled"])
    instructions = row["instructions"]
    if "name" in fields and fields["name"] is not None:
        name = _name(fields["name"])
    if "agent_id" in fields and fields["agent_id"] is not None:
        agent_id = fields["agent_id"]
        _require_agent(fleet, agent_id)
    if "enabled" in fields and fields["enabled"] is not None:
        enabled = bool(fields["enabled"])
    if "instructions" in fields and fields["instructions"] is not None:
        instructions = str(fields["instructions"]).strip()
    with fleet._conn() as conn:
        conn.execute(
            "UPDATE webhooks SET name=?, agent_id=?, enabled=?, instructions=? WHERE id=?",
            (name, agent_id, int(enabled), instructions, hook_id),
        )
    return _public(hook_id, name, agent_id, enabled, instructions, row["created_at"])


def delete_webhook(fleet: Fleet, hook_id: str) -> None:
    with fleet._conn() as conn:
        cur = conn.execute("DELETE FROM webhooks WHERE id=?", (hook_id,))
        if cur.rowcount == 0:
            raise ValueError("That webhook does not exist.")
        conn.execute("DELETE FROM webhook_deliveries WHERE webhook_id=?", (hook_id,))


def rotate_token(fleet: Fleet, hook_id: str) -> dict:
    row = _row(fleet, hook_id)
    if not row:
        raise ValueError("That webhook does not exist.")
    token = secrets.token_urlsafe(32)
    with fleet._conn() as conn:
        conn.execute("UPDATE webhooks SET token_hash=? WHERE id=?", (_hash(token), hook_id))
    return {"token": token, "path": _path(hook_id)}


def receive(fleet: Fleet, hook_id: str, token: str, payload) -> tuple[int, dict]:
    row = _row(fleet, hook_id)
    if not row:
        return 404, {"error": "Webhook not found."}
    if not isinstance(payload, dict):
        return 400, {"error": "The event has to be a JSON object."}
    if not token or not hmac.compare_digest(_hash(token), row["token_hash"]):
        _delivery(fleet, hook_id, "rejected_token", "", "Token did not match.", None)
        return 401, {"error": "Token did not match."}
    if not row["enabled"]:
        _delivery(fleet, hook_id, "rejected_disabled", "", "Webhook is off.", None)
        return 410, {"error": "This webhook is off."}
    secret_values = list(user_variables(fleet).values())
    rendered = redact(render_message(row["instructions"], payload, row), secret_values)
    stored = redact(json.dumps(payload)[:4000], secret_values)
    try:
        session = create_chat_session(fleet, row["agent_id"])
        with fleet._conn() as conn:
            conn.execute("UPDATE chat_sessions SET title=? WHERE id=?", (row["name"][:48], session["id"]))
        # The title is already set, so the payload's first line does not rename the session.
        posted = post_session_message(fleet, session["id"], rendered)
        # post_session_message stored the pre-redact path only if render already redacted. Re-store is unnecessary.
        _ = posted
        _delivery(fleet, hook_id, "processed", stored, "Accepted.", session["id"])
        return 202, {"status": "accepted", "session_id": session["id"]}
    except Exception:
        _delivery(fleet, hook_id, "error", stored, "The agent did not take this event.", None)
        return 500, {"error": "The agent did not take this event."}


def render_message(instructions: str, payload: dict, webhook: dict) -> str:
    text = (instructions or "").strip()
    if not text:
        return json.dumps(payload, indent=2)[:_MESSAGE_LIMIT]
    roots = {"payload": payload, "webhook": {"name": webhook["name"], "id": webhook["id"]}}

    def replace(match: re.Match) -> str:
        expr = match.group(1).strip()
        parsed = _PATH.match(expr)
        if not parsed:
            return match.group(0)
        value = _walk(roots[parsed.group(1)], parsed.group(2))
        if value is _MISSING:
            return ""
        as_json = bool(re.search(r"\|\s*json\s*$", expr)) or parsed.group(2) == "" or isinstance(value, (dict, list))
        if as_json and not isinstance(value, str):
            return json.dumps(value, indent=2)
        return "" if value is None else str(value)

    return _EXPR.sub(replace, text)[:_MESSAGE_LIMIT]


def _walk(value, rest: str):
    for segment in _SEG.finditer(rest):
        key, index = segment.group(1), segment.group(2)
        if key is not None:
            if not isinstance(value, dict) or key not in value:
                return _MISSING
            value = value[key]
        else:
            position = int(index)
            if not isinstance(value, list) or position >= len(value):
                return _MISSING
            value = value[position]
    return value


def _delivery(fleet: Fleet, hook_id: str, status: str, body: str, detail: str, session_id: int | None) -> None:
    with fleet._conn() as conn:
        conn.execute(
            "INSERT INTO webhook_deliveries(webhook_id, received_at, status, body, detail, session_id) VALUES(?, ?, ?, ?, ?, ?)",
            (hook_id, _now(), status, body, detail, session_id),
        )


def _row(fleet: Fleet, hook_id: str):
    with fleet._conn() as conn:
        return conn.execute("SELECT * FROM webhooks WHERE id=?", (hook_id,)).fetchone()


def _require_agent(fleet: Fleet, agent_id: str) -> None:
    try:
        fleet.get_agent(agent_id)
    except KeyError:
        raise ValueError("Pick an agent.") from None


def _name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned or len(cleaned) > _NAME_LIMIT:
        raise ValueError("Name is required.")
    return cleaned


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _path(hook_id: str) -> str:
    return f"/api/hooks/{hook_id}"


def _public(hook_id: str, name: str, agent_id: str, enabled: bool, instructions: str, created_at: str) -> dict:
    return {
        "id": hook_id,
        "name": name,
        "agent_id": agent_id,
        "enabled": enabled,
        "instructions": instructions,
        "created_at": created_at,
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def body_limit() -> int:
    return _BODY_LIMIT
