"""One conversation turn, in the shape AI QRT uses.

The session stores the transcript. A turn appends the user message, calls the
model with that whole transcript, and on tool use appends the assistant tool
call and a user tool_result before calling the model again. The next message
in the session is another turn on the same transcript.
"""

from __future__ import annotations

import json
import uuid


def display_messages(messages: list) -> list[dict]:
    """Project a transcript into the blocks the conversation renders."""
    result: list[dict] = []
    for message in messages or []:
        content = message.get("content")
        message_id = message.get("id")
        role = message.get("role")
        if isinstance(content, str):
            if content:
                result.append({
                    "id": message_id,
                    "type": "user" if role == "user" else "assistant",
                    "text": content,
                })
            continue
        for block in content or []:
            kind = block.get("type")
            if kind == "text" and (block.get("text") or ""):
                result.append({
                    "id": message_id,
                    "type": "assistant" if role == "assistant" else "user",
                    "text": block.get("text") or "",
                })
            elif kind == "thinking" and (block.get("thinking") or ""):
                result.append({
                    "id": message_id,
                    "type": "thinking",
                    "text": block.get("thinking") or "",
                })
            elif kind == "tool_use":
                result.append({
                    "id": message_id,
                    "type": "tool",
                    "title": block.get("name") or "tool",
                    "tool_name": block.get("name"),
                    "tool_id": block.get("id"),
                    "tool_input": block.get("input") or {},
                    "text": "",
                    "is_error": False,
                })
            elif kind == "tool_result":
                for item in result:
                    if item.get("tool_id") == block.get("tool_use_id"):
                        item["text"] = block.get("content") or ""
                        item["is_error"] = bool(block.get("is_error"))
                        break
    return result


def messages_for_model(messages: list) -> list[dict]:
    """The provider payload. Snapshot and archived rows stay in the transcript and off the request."""
    sent = []
    for message in messages or []:
        if message.get("archived"):
            continue
        content = message.get("content")
        if isinstance(content, list):
            blocks = [_block_for_model(block) for block in content if not block.get("deleted")]
            blocks = [block for block in blocks if block]
            if not blocks:
                continue
            sent.append({"role": message["role"], "content": blocks})
        elif content:
            sent.append({"role": message["role"], "content": content})
    return sent


def apply_model_turn(transcript: list, content: list, stop_reason: str, execute, scrub=None) -> tuple[list, bool]:
    """Append one model reply. A tool_use stop also appends the tool results and asks for another call."""
    scrub = scrub or (lambda text: text)
    working = list(transcript)
    blocks = [_stored_block(block) for block in content or []]
    blocks = [block for block in blocks if block]
    working.append({"id": str(uuid.uuid4()), "role": "assistant", "content": blocks or ""})
    uses = [block for block in blocks if block.get("type") == "tool_use"]
    if stop_reason != "tool_use" or not uses:
        return working, False
    results = []
    for block in uses:
        try:
            payload = execute(block.get("name") or "", block.get("input") or {})
            body = payload if isinstance(payload, str) else json.dumps(payload)
            is_error = False
        except Exception as exc:
            body = str(exc)
            is_error = True
        results.append({
            "type": "tool_result",
            "tool_use_id": block.get("id"),
            "content": scrub(body),
            "is_error": is_error,
        })
    working.append({"id": str(uuid.uuid4()), "role": "user", "content": results})
    return working, True


def assistant_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "".join(block.get("text") or "" for block in content or [] if block.get("type") == "text")


def close_open_tools(transcript: list, note: str) -> list:
    """Leave the transcript ending on an assistant message so the next user turn is valid."""
    working = list(transcript)
    last = working[-1] if working else None
    if last and last.get("role") == "assistant" and isinstance(last.get("content"), list):
        uses = [block for block in last["content"] if block.get("type") == "tool_use"]
        answered = set()
        if len(working) >= 2 and isinstance(working[-1].get("content"), list):
            pass
        # The tool call is the last message and has no result yet.
        if uses:
            working.append({
                "id": str(uuid.uuid4()),
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": block.get("id"),
                        "content": note,
                        "is_error": True,
                    }
                    for block in uses
                ],
            })
    if not working or working[-1].get("role") != "assistant" or assistant_text(working[-1]) == "":
        # A tool_result user message, or an assistant row that is only tool calls, still needs a closing reply
        # when the turn is over. An assistant row of only tool calls is role assistant, so check text.
        if working and working[-1].get("role") == "assistant" and assistant_text(working[-1]):
            return working
        if working and working[-1].get("role") == "assistant" and not _has_tool(working[-1]):
            return working
        working.append({"id": str(uuid.uuid4()), "role": "assistant", "content": note})
    return working


def session_public(row: dict) -> dict:
    try:
        messages = json.loads(row.get("messages") or "[]")
    except json.JSONDecodeError:
        messages = []
    return {
        "id": row["id"],
        "agent_id": row["agent_id"],
        "title": row["title"],
        "app_id": row.get("app_id"),
        "pinned": bool(row.get("pinned")),
        "origin": row.get("origin") or "chat",
        "is_running": bool(row.get("is_running")),
        "display_messages": display_messages(messages),
    }


def _has_tool(message: dict) -> bool:
    content = message.get("content")
    return isinstance(content, list) and any(block.get("type") == "tool_use" for block in content)


def _stored_block(block: dict) -> dict | None:
    kind = block.get("type")
    if kind == "text":
        return {"type": "text", "text": block.get("text") or ""}
    if kind == "thinking":
        stored = {"type": "thinking", "thinking": block.get("thinking") or ""}
        if block.get("signature"):
            stored["signature"] = block["signature"]
        return stored
    if kind == "tool_use":
        return {
            "type": "tool_use",
            "id": block.get("id") or str(uuid.uuid4()),
            "name": block.get("name") or "",
            "input": block.get("input") or {},
        }
    return None


def _block_for_model(block: dict) -> dict | None:
    kind = block.get("type")
    if kind == "text":
        return {"type": "text", "text": block.get("text") or ""}
    if kind == "thinking":
        if not block.get("signature"):
            return None
        return {"type": "thinking", "thinking": block.get("thinking") or "", "signature": block["signature"]}
    if kind == "tool_use":
        return {
            "type": "tool_use",
            "id": block.get("id"),
            "name": block.get("name"),
            "input": block.get("input") or {},
        }
    if kind == "tool_result":
        return {
            "type": "tool_result",
            "tool_use_id": block.get("tool_use_id"),
            "content": block.get("content") or "",
            "is_error": bool(block.get("is_error")),
        }
    return None
