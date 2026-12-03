"""Read a product's Slack channel and let the reviewer decide.

The channel is read about once a minute. A new reply from that product's bot
is handed to the reviewer with the thread, and the reviewer says whether the
bot did its job. A quiet minute does not call the model. A miss becomes an
issue the coder works: prompt, skill, or code, whichever the coder judges
will fix the job.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

_lock = threading.Lock()
_started = False
# About once a minute. Faster than 30 seconds is ignored so Slack is not polled in a tight loop.
WATCH_SECONDS = 60
WATCH_FLOOR_SECONDS = 30


def watch_seconds() -> int:
    try:
        requested = int(os.environ.get("JOPS_SLACK_WATCH_SECONDS") or WATCH_SECONDS)
    except ValueError:
        requested = WATCH_SECONDS
    return min(max(requested, WATCH_FLOOR_SECONDS), WATCH_SECONDS)


def start_slack_watch(fleet) -> None:
    global _started
    if _started:
        return
    _started = True
    interval = watch_seconds()

    def loop() -> None:
        while True:
            try:
                watch_once(fleet)
            except Exception as exc:
                print(f"[jops] slack watch failed: {exc}")
            time.sleep(interval)

    threading.Thread(target=loop, name="jops-slack-watch", daemon=True).start()


def watch_once(fleet, *, work: bool = True, fetch=None, judge=None, bot_user: str | None = None) -> list[dict]:
    """Judge unseen bot replies. Tests pass fetch and judge so no network or model is required."""
    if not _lock.acquire(blocking=False):
        return []
    try:
        return _watch(fleet, work=work, fetch=fetch, judge=judge, bot_user=bot_user)
    finally:
        _lock.release()


def parse_verdict(text: str) -> dict | None:
    start = (text or "").find("{")
    end = (text or "").rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "ok" not in data:
        return None
    return data


def _watch(fleet, *, work: bool, fetch, judge, bot_user: str | None) -> list[dict]:
    from fleet.credentials import slack_bot_token
    token = slack_bot_token(fleet)
    if not token:
        return []
    if judge is None and not (fleet.get_secret("ANTHROPIC_API_KEY") or fleet.get_secret("anthropic_api_key")):
        return []
    if bot_user is None:
        bot_user = _bot_user(token)
    if not bot_user:
        return []
    judge = judge or _judge
    results = []
    for app in _apps(fleet):
        channel = (app.get("slack_channel") or "").strip()
        reviewer = app.get("qa_agent")
        if not channel or not reviewer:
            continue
        cursor = None
        new_cursor = None
        try:
            if fetch is None:
                cursor = _cursor(fleet, app["id"], channel)
                threads, new_cursor = _fetch_new(token, channel, cursor)
            else:
                threads = fetch(token, channel)
        except (urllib.error.URLError, RuntimeError, TimeoutError, json.JSONDecodeError) as exc:
            _channel_check(fleet, app["id"], "unreachable", f"Slack could not be read ({exc}).")
            print(f"[jops] slack watch could not read {channel}: {exc}")
            continue
        if fetch is None and not cursor:
            _set_cursor(fleet, app["id"], channel, new_cursor)
            _channel_check(fleet, app["id"], "ok", "Watching from now. Older messages were left alone.")
            continue
        _channel_check(fleet, app["id"], "ok", "The engineering channel was read.")
        seen = _seen(fleet, app["id"], channel)
        pending = []
        for messages in threads:
            replies = [
                message for message in messages
                if message.get("user") == bot_user
                and message.get("ts")
                and message.get("thread_ts")
                and message.get("thread_ts") != message.get("ts")
                and message["ts"] not in seen
                and (not cursor or _after(message["ts"], cursor))
            ]
            if replies:
                pending.append((replies[0]["ts"], messages))
        pending.sort(key=lambda item: item[0])
        caught = False
        for ts, messages in pending:
            thread = _format(messages)
            try:
                raw = judge(fleet, app, thread)
            except Exception as exc:
                print(f"[jops] slack watch judgment failed: {exc}")
                caught = True
                break
            verdict = parse_verdict(raw if isinstance(raw, str) else (raw or {}).get("message") or "")
            if verdict is None:
                _mark(fleet, app["id"], channel, ts, "unparsed")
                print("[jops] slack watch got no verdict and will not retry that reply")
                continue
            _mark(fleet, app["id"], channel, ts, "ok" if verdict.get("ok") else "miss")
            if verdict.get("ok") is not False:
                results.append({"opened": False, "ts": ts})
                continue
            issue = fleet.report_issue(
                app["id"],
                str(verdict.get("title") or "Jarvis missed the job")[:140],
                issue_summary(verdict, channel, ts),
                workflow="slack_review",
                step="thread_reply",
            )
            result = {"opened": True, "ts": ts, "issue": issue}
            if work:
                try:
                    result["coder"] = fleet.run_coder(issue["id"], private_context=thread)
                except Exception as exc:
                    result["coder_error"] = str(exc)
            results.append(result)
            print(f"[jops] slack watch opened an issue: {issue['title']}")
        if new_cursor and not caught:
            _set_cursor(fleet, app["id"], channel, new_cursor)
    return results


def issue_summary(verdict: dict, channel: str, ts: str) -> str:
    """What gets stored and shown. The Slack transcript stays out of the issue."""
    return "\n\n".join([
        str(verdict.get("what_happened") or "").strip(),
        "What the job required:\n" + str(verdict.get("what_the_job_required") or "").strip(),
        "Decide the fix yourself. Change the prompt, a skill, or the code so the next reply does the job. Do not copy a Slack thread into the issue, a comment, or a pull request.",
        f"Channel: {channel}\nReply ts: {ts}",
    ])


def redact_slack_thread(body: str) -> str:
    head, marker, _tail = (body or "").partition("\n\nThread:\n")
    return head.rstrip() if marker else (body or "")


def scrub_saved_threads(fleet) -> int:
    """Remove Slack transcripts already stored on issues, including the GitHub copy."""
    changed = []
    with fleet._conn() as conn:
        rows = conn.execute("SELECT id, app_id, repo, github_number, body FROM issues").fetchall()
        for row in rows:
            cleaned = redact_slack_thread(row["body"] or "")
            if cleaned == (row["body"] or ""):
                continue
            conn.execute("UPDATE issues SET body=? WHERE id=?", (cleaned, row["id"]))
            changed.append((row, cleaned))
    for row, cleaned in changed:
        if not row["github_number"] or not row["repo"]:
            continue
        try:
            app = fleet.get_app(row["app_id"])
            fleet._github_for_app(app).update_issue(row["repo"], int(row["github_number"]), cleaned)
        except Exception as exc:
            print(f"[jops] could not remove a Slack thread from GitHub issue #{row['github_number']}: {exc}")
    return len(changed)


def _channel_check(fleet, app_id: str, status: str, detail: str) -> None:
    from fleet.credentials import record
    record(fleet, f"slack-channel:{app_id}", "Engineering channel", status, detail)


def _apps(fleet) -> list[dict]:
    with fleet._conn() as conn:
        rows = conn.execute("SELECT record FROM apps").fetchall()
    return [json.loads(row["record"]) for row in rows]


def _cursor(fleet, app_id: str, channel: str) -> str | None:
    with fleet._conn() as conn:
        row = conn.execute(
            "SELECT verdict FROM slack_seen WHERE app_id=? AND channel=? AND ts='cursor'",
            (app_id, channel),
        ).fetchone()
    return row["verdict"] if row else None


def _set_cursor(fleet, app_id: str, channel: str, ts: str) -> None:
    _mark(fleet, app_id, channel, "cursor", ts)


def _after(ts: str, cursor: str) -> bool:
    try:
        return float(ts) > float(cursor)
    except ValueError:
        return ts > cursor


def _seen(fleet, app_id: str, channel: str) -> set[str]:
    with fleet._conn() as conn:
        rows = conn.execute(
            "SELECT ts FROM slack_seen WHERE app_id=? AND channel=?",
            (app_id, channel),
        ).fetchall()
    return {row["ts"] for row in rows}


def _mark(fleet, app_id: str, channel: str, ts: str, verdict: str) -> None:
    with fleet._conn() as conn:
        conn.execute(
            "INSERT INTO slack_seen(app_id, channel, ts, verdict) VALUES(?,?,?,?) "
            "ON CONFLICT(app_id, channel, ts) DO UPDATE SET verdict=excluded.verdict",
            (app_id, channel, ts, verdict),
        )


def _format(messages: list[dict]) -> str:
    lines = []
    for message in messages:
        who = message.get("user") or message.get("bot_id") or "unknown"
        lines.append(f"{who} {message.get('ts') or ''}: {message.get('text') or ''}")
    return "\n".join(lines)


def _judge(fleet, app: dict, thread: str) -> str:
    outcome = fleet.run_agent(app["qa_agent"], _ask(thread))
    return outcome.get("message") or ""


def _ask(thread: str) -> str:
    return (
        "Read this engineering-review thread the way the product owner would on a spot check.\n\n"
        "Decide whether the newest reply from the product's own bot did its job. "
        "The job is described in your skill. Judge this thread. Do not apply a phrase list.\n\n"
        "Reply with one JSON object and no other text. "
        "Do not quote the thread, name a customer, or paste message text into the JSON.\n"
        'If the bot did the job: {"ok": true}\n'
        "If it did not: "
        '{"ok": false, "title": "short title", "what_happened": "what you saw", '
        '"what_the_job_required": "what it should have done"}\n\n'
        "Thread:\n"
        f"{thread[:8000]}"
    )


def _fetch_new(token: str, channel: str, cursor: str | None) -> tuple[list[list[dict]], str]:
    """Read only what moved after the cursor. The first call stores the cursor and returns nothing."""
    if not cursor:
        return [], f"{time.time():.6f}"
    history = _slack(token, "conversations.history", {"channel": channel, "oldest": cursor, "limit": "100"})
    if not history.get("ok"):
        raise RuntimeError(history.get("error") or "conversations.history failed")
    threads = []
    high = cursor
    for message in history.get("messages") or []:
        ts = message.get("ts") or ""
        newest = message.get("latest_reply") or ts
        if not newest or not _after(newest, cursor):
            continue
        high = newest if _after(newest, high) else high
        if message.get("reply_count"):
            replies = _slack(token, "conversations.replies", {"channel": channel, "ts": ts, "limit": "100"})
            if replies.get("ok"):
                threads.append(replies.get("messages") or [])
            continue
        threads.append([message])
    return threads, high


def _bot_user(token: str) -> str:
    from fleet.credentials import JONATHAN_SLACK_ID
    payload = _slack(token, "auth.test", {})
    user_id = payload.get("user_id") or ""
    if not payload.get("ok") or user_id == JONATHAN_SLACK_ID:
        return ""
    return user_id


def _slack(token: str, method: str, query: dict) -> dict:
    from fleet.credentials import slack_read
    return slack_read(token, method, query)
