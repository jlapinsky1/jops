"""Pull an app's Netlify and Render logs and count each catalog step.

A catalog step is identified by the JSON line the app logs
(`workflow`, `step`, `outcome`) or, failing that, by the function that owns the step.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


def breakdown(fleet, app_id: str, workflow: str | None = None, step: str | None = None) -> dict:
    app = fleet.get_app(app_id)
    steps = [
        item for item in (app.get("steps") or [])
        if (not workflow or item.get("workflow") == workflow) and (not step or item.get("step") == step)
    ]
    notes: list[str] = []
    blocked = False
    text = ""
    from fleet.credentials import render_service_id
    from fleet.vault import platform_secret
    sources = set(app.get("log_sources") or [])
    netlify = platform_secret(fleet, "netlify_token")
    site = app.get("deploy_site")
    if "netlify" not in sources and app.get("deploy_target") != "netlify" and not site:
        site = None
    elif not site:
        notes.append("Netlify logs need deploy_site on the app.")
        blocked = True
    elif not netlify:
        notes.append("Netlify rejected the read: NETLIFY_TOKEN is not stored.")
        _remember(fleet, app["id"], "netlify", "missing", notes[-1])
        blocked = True
    else:
        chunk, note, failed = _netlify(netlify, site)
        text += "\n" + chunk
        if note:
            notes.append(note)
        if failed:
            _remember(fleet, app["id"], "netlify", failed, note or "Netlify refused the token.")
            blocked = True
    render_token = platform_secret(fleet, "render_token")
    service = render_service_id(fleet, app) if ("render" in sources or app.get("deploy_target") == "render" or app.get("render_service_secret")) else ""
    secret_name = (app.get("render_service_secret") or "RENDER_SERVICE").strip()
    if "render" not in sources and app.get("deploy_target") != "render" and not app.get("render_service_secret"):
        service = ""
    elif not service:
        notes.append(f"Render logs were not read: {secret_name} is not stored.")
        _remember(fleet, app["id"], "render", "missing", notes[-1])
        blocked = True
    elif not render_token:
        notes.append("Render logs were not read: RENDER_TOKEN is not stored.")
        _remember(fleet, app["id"], "render", "missing", notes[-1])
        blocked = True
    else:
        chunk, note, failed = _render(render_token, service)
        text += "\n" + chunk
        if note:
            notes.append(note)
        if failed:
            _remember(fleet, app["id"], "render", failed, note or "Render refused the token.")
            blocked = True
        for name in app.get("render_log_secrets") or []:
            extra = platform_secret(fleet, name)
            if not extra or extra == service:
                continue
            chunk, note, failed = _render(render_token, extra)
            text += "\n" + chunk
            if note:
                notes.append(note)
            if failed:
                _remember(fleet, app["id"], "render", failed, note or "Render refused the token.")
                blocked = True
    return {
        "ok": not blocked,
        "output": " ".join(notes),
        "steps": steps_from_text(steps, text),
        "notes": notes,
    }


def _remember(fleet, app_id: str, source: str, status: str, detail: str) -> None:
    from fleet.credentials import record
    title = "Netlify logs" if source == "netlify" else "Render logs"
    record(fleet, f"{source}:{app_id}", title, status, detail)


def steps_from_text(steps: list, text: str) -> list[dict]:
    return [_count(item, text) for item in steps]


def _count(step: dict, text: str) -> dict:
    ok = 0
    failed = 0
    last_error = None
    owner = step.get("owner") or ""
    for line in text.splitlines():
        event = _event(line)
        if event and event.get("workflow") == step.get("workflow") and event.get("step") == step.get("step"):
            if event.get("outcome") == "failed":
                failed += 1
                last_error = event.get("error") or last_error
            elif event.get("outcome") == "ok":
                ok += 1
            continue
        if owner and owner in line and _looks_like_error(line):
            failed += 1
            last_error = line.strip()[:500]
    return {
        "workflow": step.get("workflow"),
        "step": step.get("step"),
        "owner": owner,
        "failure": step.get("failure"),
        "ok": ok,
        "failed": failed,
        "last_error": last_error,
    }


def _event(line: str) -> dict | None:
    start = line.find("{")
    if start < 0:
        return None
    try:
        payload = json.loads(line[start:])
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or "workflow" not in payload or "step" not in payload:
        return None
    return payload


def _looks_like_error(line: str) -> bool:
    lowered = line.lower()
    return any(word in lowered for word in ("error", "traceback", "exception", "failed"))


def _netlify(token: str, site: str) -> tuple[str, str | None, str | None]:
    from fleet.credentials import netlify_site_keys
    last = 404
    for key in netlify_site_keys(site):
        status, body = _get(f"https://api.netlify.com/api/v1/sites/{urllib.parse.quote(key)}/logs?source=functions", token)
        last = status
        if status in (401, 403):
            return "", f"Netlify rejected NETLIFY_TOKEN (HTTP {status}). The function logs were not read.", "rejected"
        if status == 200:
            return body, None, None
        deploy_status, deploys = _get(
            f"https://api.netlify.com/api/v1/sites/{urllib.parse.quote(key)}/deploys?per_page=1",
            token,
        )
        if deploy_status in (401, 403):
            return "", f"Netlify rejected NETLIFY_TOKEN (HTTP {deploy_status}). The function logs were not read.", "rejected"
        if deploy_status == 404:
            continue
        last = status
        if deploy_status == 200:
            try:
                rows = json.loads(deploys)
                deploy_id = rows[0]["id"] if rows else None
            except (json.JSONDecodeError, KeyError, IndexError, TypeError):
                deploy_id = None
            if deploy_id:
                log_status, log_body = _get(f"https://api.netlify.com/api/v1/deploys/{deploy_id}/log", token)
                if log_status in (401, 403):
                    return "", f"Netlify rejected NETLIFY_TOKEN (HTTP {log_status}). The function logs were not read.", "rejected"
                if log_status == 200:
                    return log_body, f"Function log endpoint returned {status}. Showing the latest deploy log.", None
    if last == 404:
        return "", f"Netlify has no site for {site}. The function logs were not read.", "rejected"
    return "", f"Netlify logs returned {last}. The function logs were not read.", "unreachable"


def _render(token: str, service: str) -> tuple[str, str | None, str | None]:
    query = urllib.parse.urlencode({"resource": service, "limit": 200, "direction": "backward"})
    status, body = _get(f"https://api.render.com/v1/logs?{query}", token)
    if status in (401, 403):
        return "", f"Render rejected RENDER_TOKEN (HTTP {status}). Render logs were not read.", "rejected"
    if status != 200:
        return "", f"Render logs returned {status}. Render logs were not read.", "unreachable"
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body, None, None
    rows = payload.get("logs") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        return body, None, None
    lines = []
    for row in rows:
        if isinstance(row, dict):
            lines.append(str(row.get("message") or row.get("text") or ""))
        else:
            lines.append(str(row))
    return "\n".join(lines), None, None


def _get(url: str, token: str) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "JOPS",
    })
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")[:200_000]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")[:2000]
    except urllib.error.URLError as exc:
        return 0, str(exc.reason)
