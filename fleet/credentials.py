"""Check the credentials monitoring depends on, and remember the result.

A 401 is a failed check. The home page reads these rows. The token value is never stored here.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from fleet.vault import platform_secret

FRESH_MINUTES = 5
_SITE_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def record(fleet, name: str, title: str, status: str, detail: str) -> None:
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with fleet._conn() as conn:
        conn.execute(
            """INSERT INTO credential_checks(name, title, status, detail, checked_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET
                 title=excluded.title, status=excluded.status,
                 detail=excluded.detail, checked_at=excluded.checked_at""",
            (name, title, status, detail, checked),
        )


def listed(fleet) -> list[dict]:
    with fleet._conn() as conn:
        rows = conn.execute(
            "SELECT name, title, status, detail, checked_at FROM credential_checks ORDER BY name"
        ).fetchall()
    return [dict(row) for row in rows]


def note_intake(fleet, status: str, detail: str) -> None:
    record(fleet, "intake", "Rivet intake", status, detail)


def refresh(fleet, *, force: bool = False) -> list[dict]:
    """Probe stored credentials unless a fresh result is already stored."""
    _intake_presence(fleet)
    jobs = _jobs(fleet)
    if not force and _fresh(fleet, jobs):
        return listed(fleet)
    if jobs:
        with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as pool:
            for item in pool.map(_run, jobs):
                record(fleet, item["name"], item["title"], item["status"], item["detail"])
    return listed(fleet)


def netlify_site_keys(site: str) -> list[str]:
    """Keys the Netlify API accepts. A project name is not one of them."""
    site = (site or "").strip()
    if not site:
        return []
    if "." in site or _SITE_ID.match(site):
        return [site]
    return [f"{site}.netlify.app", site]


def classify_http(status: int) -> str:
    if status == 200:
        return "ok"
    if status in (401, 403):
        return "rejected"
    return "unreachable"


def _intake_presence(fleet) -> None:
    if fleet.get_secret("intake_token"):
        current = next((row for row in listed(fleet) if row["name"] == "intake"), None)
        if current is None:
            note_intake(fleet, "ok", "The intake token is stored. A refused post will replace this line.")
        return
    note_intake(fleet, "missing", "JOPS has no intake token, so a Rivet post is refused.")


def _fresh(fleet, jobs: list[dict]) -> bool:
    rows = {row["name"]: row for row in listed(fleet)}
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=FRESH_MINUTES)
    for job in jobs:
        row = rows.get(job["name"])
        if not row:
            return False
        try:
            checked = datetime.fromisoformat(row["checked_at"])
        except ValueError:
            return False
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        if checked < cutoff:
            return False
    return True


def _jobs(fleet) -> list[dict]:
    jobs = [
        {"name": "anthropic", "title": "Claude", "probe": "anthropic", "fleet": fleet},
        {"name": "supabase", "title": "Rivet database", "probe": "supabase", "fleet": fleet},
    ]
    with fleet._conn() as conn:
        apps = [json.loads(row["record"]) for row in conn.execute("SELECT record FROM apps")]
    for app in apps:
        app_id = app.get("id") or app.get("app_id")
        label = app.get("name") or app_id
        jobs.append({"name": f"netlify:{app_id}", "title": f"{label} Netlify logs", "probe": "netlify", "app": app, "fleet": fleet})
        jobs.append({"name": f"render:{app_id}", "title": f"{label} Render logs", "probe": "render", "app": app, "fleet": fleet})
        jobs.append({"name": f"github:{app_id}", "title": f"{label} GitHub", "probe": "github", "app": app, "fleet": fleet})
    return jobs


def _run(job: dict) -> dict:
    try:
        status, detail = _probe(job)
    except Exception as exc:
        status, detail = "unreachable", _safe(str(exc))
    return {"name": job["name"], "title": job["title"], "status": status, "detail": detail}


def _probe(job: dict) -> tuple[str, str]:
    fleet = job["fleet"]
    kind = job["probe"]
    if kind == "anthropic":
        return _anthropic(fleet)
    if kind == "supabase":
        return _supabase(fleet)
    app = job["app"]
    if kind == "netlify":
        return _netlify(fleet, app)
    if kind == "render":
        return _render(fleet, app)
    if kind == "github":
        return _github(fleet, app)
    return "unreachable", "No check is defined for this credential."


def _netlify(fleet, app: dict) -> tuple[str, str]:
    token = platform_secret(fleet, "netlify_token")
    site = app.get("deploy_site")
    if not token:
        return "missing", "NETLIFY_TOKEN is not stored. JOPS cannot read the function logs."
    if not site:
        return "missing", "The catalog has no deploy site, so the Netlify logs have nowhere to be read."
    last = 0
    for key in netlify_site_keys(site):
        status, _body = _request(
            f"https://api.netlify.com/api/v1/sites/{urllib.parse.quote(key)}",
            {"Authorization": f"Bearer {token}"},
        )
        last = status
        kind = classify_http(status)
        if kind == "ok":
            return kind, f"Netlify accepted the token for {key}."
        if kind == "rejected":
            return kind, f"Netlify rejected NETLIFY_TOKEN (HTTP {status}). The function logs are not being read."
        if status != 404:
            return kind, f"Netlify could not be reached (HTTP {status}). The function logs were not read."
    return "rejected", (
        f"Netlify has no site for {site}. The API accepts the project id or {site}.netlify.app, "
        f"and that lookup returned HTTP {last}."
    )


def _render(fleet, app: dict) -> tuple[str, str]:
    token = platform_secret(fleet, "render_token")
    service = app.get("render_service") or platform_secret(fleet, "render_service")
    if not service:
        return "missing", "RENDER_SERVICE is not stored. JOPS has no Render service id to read."
    if not token:
        return "missing", "RENDER_TOKEN is not stored. JOPS cannot read Render logs."
    status, _body = _request(
        f"https://api.render.com/v1/services/{service}",
        {"Authorization": f"Bearer {token}"},
    )
    kind = classify_http(status)
    if kind == "ok":
        return kind, "Render accepted the token for that service."
    if status == 404:
        return "rejected", "Render has no service with the stored RENDER_SERVICE id."
    if kind == "rejected":
        return kind, f"Render rejected RENDER_TOKEN (HTTP {status}). Render logs are not being read."
    return kind, f"Render could not be reached (HTTP {status}). Render logs were not read."


def _github(fleet, app: dict) -> tuple[str, str]:
    token = platform_secret(fleet, "github_token")
    repo = app.get("github_repo") or ""
    if not token:
        return "missing", "GITHUB_TOKEN is not stored. A failed step cannot open a GitHub issue."
    if not repo:
        return "missing", "The catalog has no GitHub repo."
    status, _body = _request(
        f"https://api.github.com/repos/{repo}",
        {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "JOPS"},
    )
    kind = classify_http(status)
    if kind == "ok":
        return kind, f"GitHub accepted the token for {repo}."
    if kind == "rejected":
        return kind, f"GitHub rejected GITHUB_TOKEN (HTTP {status}). Issues and pull requests will not be opened."
    return kind, f"GitHub could not be reached (HTTP {status})."


def _anthropic(fleet) -> tuple[str, str]:
    token = fleet.get_secret("ANTHROPIC_API_KEY") or fleet.get_secret("anthropic_api_key")
    if not token:
        return "missing", "ANTHROPIC_API_KEY is not stored. A session cannot call the model."
    status, _body = _request(
        "https://api.anthropic.com/v1/models",
        {"x-api-key": token, "anthropic-version": "2023-06-01"},
    )
    kind = classify_http(status)
    if kind == "ok":
        return kind, "Claude accepted the API key."
    if kind == "rejected":
        return kind, f"Claude rejected ANTHROPIC_API_KEY (HTTP {status}). Sessions cannot get a model reply."
    return kind, f"Claude could not be reached (HTTP {status})."


def _supabase(fleet) -> tuple[str, str]:
    url = fleet.get_secret("SUPABASE_DB_URL")
    if not url:
        return "missing", "SUPABASE_DB_URL is not stored. The database skill cannot run a query."
    try:
        import psycopg
        with psycopg.connect(url, connect_timeout=5) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        text = _safe(str(exc)).replace(url, "[redacted]")
        return "rejected", f"The Rivet database refused the connection. {text}"
    return "ok", "The Rivet database accepted the connection."


def _request(url: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={**headers, "User-Agent": "JOPS"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, ""
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except urllib.error.URLError:
        return 0, ""


def _safe(text: str) -> str:
    return text.replace("\n", " ")[:300]
