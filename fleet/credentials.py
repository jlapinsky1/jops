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


def render_service_id(fleet, app: dict) -> str:
    """The Render service for this product. A named secret does not fall through to Rivet's id."""
    secret_name = (app.get("render_service_secret") or "").strip()
    if secret_name:
        return platform_secret(fleet, secret_name) or ""
    named = (app.get("render_service") or "").strip()
    if named:
        return named
    return platform_secret(fleet, "render_service") or ""


def _watches(app: dict, source: str) -> bool:
    sources = app.get("log_sources") or []
    if source in sources:
        return True
    if source == "netlify":
        return app.get("deploy_target") == "netlify" or bool(app.get("deploy_site"))
    return app.get("deploy_target") == "render" or bool(app.get("render_service") or app.get("render_service_secret"))


def _app_has_tool(app: dict, tool_name: str) -> bool:
    """True if any agent in this app is granted the named tool."""
    for grants in (app.get("agents") or {}).values():
        if tool_name in (grants.get("tools") or []):
            return True
    return False


def _jobs(fleet) -> list[dict]:
    jobs = [
        {"name": "anthropic", "title": "Claude", "probe": "anthropic", "fleet": fleet},
        {"name": "supabase", "title": "Rivet database", "probe": "supabase", "fleet": fleet},
    ]
    with fleet._conn() as conn:
        apps = [json.loads(row["record"]) for row in conn.execute("SELECT record FROM apps")]
    needs_jira = False
    needs_ts = False
    for app in apps:
        app_id = app.get("id") or app.get("app_id")
        label = app.get("name") or app_id
        if _watches(app, "netlify"):
            jobs.append({"name": f"netlify:{app_id}", "title": f"{label} Netlify logs", "probe": "netlify", "app": app, "fleet": fleet})
        if _watches(app, "render"):
            jobs.append({"name": f"render:{app_id}", "title": f"{label} Render logs", "probe": "render", "app": app, "fleet": fleet})
        jobs.append({"name": f"github:{app_id}", "title": f"{label} GitHub", "probe": "github", "app": app, "fleet": fleet})
        if app.get("slack_channel"):
            jobs.append({"name": f"slack:{app_id}", "title": f"{label} Slack", "probe": "slack", "app": app, "fleet": fleet})
        if _app_has_tool(app, "jira_get_issue") or _app_has_tool(app, "jira_board"):
            needs_jira = True
        if _app_has_tool(app, "ts_get_ticket") or _app_has_tool(app, "ts_get_actions"):
            needs_ts = True
    if needs_jira:
        jobs.append({"name": "jira", "title": "Jira", "probe": "jira", "fleet": fleet})
    if needs_ts:
        jobs.append({"name": "teamsupport", "title": "TeamSupport", "probe": "teamsupport", "fleet": fleet})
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
    if kind == "jira":
        return _jira(fleet)
    if kind == "teamsupport":
        return _teamsupport(fleet)
    app = job["app"]
    if kind == "netlify":
        return _netlify(fleet, app)
    if kind == "render":
        return _render(fleet, app)
    if kind == "github":
        return _github(fleet, app)
    if kind == "slack":
        return _slack(fleet)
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
    service = render_service_id(fleet, app)
    secret_name = (app.get("render_service_secret") or "RENDER_SERVICE").strip()
    if not service:
        return "missing", f"{secret_name} is not stored. JOPS has no Render service id to read."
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


JONATHAN_SLACK_ID = "U03NSET26AG"
SLACK_READS = frozenset({
    "auth.test",
    "conversations.history",
    "conversations.replies",
    "conversations.info",
})


def slack_read(token: str, method: str, query: dict | None = None) -> dict:
    """GET a Slack read method. Anything else is refused, including chat.postMessage."""
    if method not in SLACK_READS:
        raise RuntimeError(f"Slack is read-only. Refused {method}.")
    url = "https://slack.com/api/" + method
    if query:
        url += "?" + urllib.parse.urlencode(query)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "User-Agent": "JOPS"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"http {exc.code}"}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": str(exc.reason)}


def slack_bot_token(fleet) -> str:
    """The Jarvis bot token. Jonathan's user token is never a send or read credential."""
    personal = fleet.get_secret("SLACK_USER_TOKEN") or fleet.get_secret("slack_user_token")
    token = platform_secret(fleet, "SLACK_BOT_TOKEN") or ""
    if not token or token == personal:
        return ""
    return token


def _slack(fleet) -> tuple[str, str]:
    token = slack_bot_token(fleet)
    if not token:
        return "missing", "SLACK_BOT_TOKEN is not stored. JOPS will not read Slack with Jonathan's user token."
    try:
        payload = slack_read(token, "auth.test")
    except urllib.error.URLError as exc:
        return "unreachable", f"Slack could not be reached. {exc.reason}"
    status = 200 if payload.get("ok") or payload.get("error") else 0
    if payload.get("error", "").startswith("http "):
        status = int(payload["error"].split()[-1])
    body = json.dumps(payload)
    if status != 200:
        kind = classify_http(status)
        if kind == "rejected":
            return kind, f"Slack rejected SLACK_BOT_TOKEN (HTTP {status})."
        return kind, f"Slack could not be reached (HTTP {status})."
    try:
        payload = json.loads(body) if body else {}
    except json.JSONDecodeError:
        payload = {}
    if payload.get("user_id") == JONATHAN_SLACK_ID:
        return "rejected", "SLACK_BOT_TOKEN authenticates as Jonathan Lapinsky. Store the Jarvis bot token."
    if payload.get("ok") is False:
        return "rejected", f"Slack rejected SLACK_BOT_TOKEN ({payload.get('error') or 'auth.test'})."
    return "ok", "Slack accepted the Jarvis bot token."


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


def _jira(fleet) -> tuple[str, str]:
    server = fleet.get_secret("JIRA_SERVER_URL")
    email = fleet.get_secret("JIRA_EMAIL")
    token = fleet.get_secret("JIRA_API_TOKEN")
    if not server:
        return "missing", "JIRA_SERVER_URL is not stored. The reviewer cannot read Jira."
    if not email or not token:
        return "missing", "JIRA_EMAIL or JIRA_API_TOKEN is not stored. The reviewer cannot read Jira."
    import base64
    cred = base64.b64encode(f"{email}:{token}".encode()).decode()
    status, _body = _request(
        f"{server.rstrip('/')}/rest/api/3/myself",
        {"Authorization": f"Basic {cred}", "Accept": "application/json"},
    )
    kind = classify_http(status)
    if kind == "ok":
        return kind, "Jira accepted the credentials."
    if kind == "rejected":
        return kind, f"Jira rejected the credentials (HTTP {status}). The reviewer cannot read boards."
    return kind, f"Jira could not be reached (HTTP {status})."


def _teamsupport(fleet) -> tuple[str, str]:
    username = fleet.get_secret("TEAMSUPPORT_USERNAME")
    password = fleet.get_secret("TEAMSUPPORT_PASSWORD")
    if not username or not password:
        return "missing", "TEAMSUPPORT_USERNAME or TEAMSUPPORT_PASSWORD is not stored. The reviewer cannot read tickets."
    import base64
    base = (fleet.get_secret("TEAMSUPPORT_URL") or "https://app.na5.teamsupport.com/api/json/tickets/").rstrip("/")
    cred = base64.b64encode(f"{username}:{password}".encode()).decode()
    # Probe with a minimal request — fetch a single ticket list page
    status, _body = _request(
        f"{base}?pageSize=1",
        {"Authorization": f"Basic {cred}", "Accept": "application/json"},
    )
    kind = classify_http(status)
    if kind == "ok":
        return kind, "TeamSupport accepted the credentials."
    if kind == "rejected":
        return kind, f"TeamSupport rejected the credentials (HTTP {status}). The reviewer cannot read tickets."
    return kind, f"TeamSupport could not be reached (HTTP {status})."


def _request(url: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={**headers, "User-Agent": "JOPS"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status, resp.read().decode()[:2000]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:2000]
    except urllib.error.URLError:
        return 0, ""


def _safe(text: str) -> str:
    return text.replace("\n", " ")[:300]
