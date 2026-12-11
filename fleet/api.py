"""HTTP surface. The intake token is checked against the secret store, not a file."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from fleet.console import (
    create_agent, create_chat_session, create_skill, delete_chat_session,
    post_session_message, save_skill, set_session_agent, snapshot,
)
from fleet.skill_runner import run_skill_script
from fleet.vault import delete_variable, upsert_variable
from fleet.webhooks import body_limit, create_webhook, delete_webhook, receive, rotate_token, update_webhook
from fleet.core import Fleet
from fleet.google_auth import (
    SESSION_COOKIE, STATE_COOKIE, TOTP_PENDING_COOKIE, SignInFailed,
    authorization_url, exchange_code, google_certs,
    google_configured, issue_session, issue_totp_pending, login_page,
    read_session, read_totp_pending, redirect_uri,
    safe_next, totp_enabled, totp_page, verify_id_token, allowed_emails, _env,
)

INTAKE_HEADER = "authorization"


def create_app(fleet: Fleet) -> FastAPI:
    app = FastAPI(title="JOPS", docs_url=None, redoc_url=None, openapi_url=None)

    def authorized(request: Request) -> bool:
        expected = fleet.get_secret("intake_token")
        if not expected:
            return False
        header = request.headers.get(INTAKE_HEADER, "")
        return header == f"Bearer {expected}"

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/apps")
    async def save_app(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        fleet.save_app(await request.json())
        return {"ok": True}

    @app.post("/alerts/log")
    async def alerts_log(request: Request):
        if not authorized(request):
            from fleet.credentials import note_intake
            note_intake(fleet, "rejected", "A post to /alerts/log was refused. The bearer token does not match JOPS_INTAKE_TOKEN.")
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from fleet.credentials import note_intake
        note_intake(fleet, "ok", "The last catalog post was accepted.")
        result = fleet.ingest_log(await request.json())
        if result.get("opened"):
            try:
                result["coder"] = fleet.run_coder(result["issue"]["id"])
            except Exception as exc:
                result["coder_error"] = str(exc)
        return result

    @app.post("/issues/report")
    async def report(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        issue = fleet.report_issue(
            body["app_id"],
            body["title"],
            body.get("body") or body.get("chat") or "",
            business_id=body.get("business_id"),
            user_id=body.get("user_id"),
            email=body.get("email"),
            workflow=body.get("workflow"),
            step=body.get("step"),
            work_item_id=body.get("work_item_id"),
        )
        payload = {"issue_id": issue["id"], "number": issue["github_number"], "stage": issue["stage"]}
        try:
            payload["coder"] = fleet.run_coder(issue["id"])
        except Exception as exc:
            payload["coder_error"] = str(exc)
        return payload

    @app.get("/issues")
    def list_issues(request: Request, app_id: str, business_id: str, user_id: str):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        rows = fleet.list_issues(app_id, business_id, user_id)
        return {"issues": [
            {"issue_id": row["id"], "number": row["github_number"], "title": row["title"], "stage": row["stage"]}
            for row in rows
        ]}

    @app.post("/issues/{issue_id}/comment")
    async def comment(issue_id: int, request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return fleet.comment_issue(
                issue_id, body["body"],
                business_id=body.get("business_id"), user_id=body.get("user_id"),
            )
        except PermissionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=403)

    def console_allowed(request: Request) -> bool:
        return read_session(fleet, request.cookies.get(SESSION_COOKIE)) is not None

    def cookie_flags(request: Request) -> dict:
        public = _env("JOPS_PUBLIC_URL")
        return {
            "httponly": True,
            "samesite": "lax",
            "secure": request.url.scheme == "https" or public.startswith("https://"),
            "path": "/",
        }

    @app.get("/login")
    def login(error: str = ""):
        allowed_errors = {
            "config", "denied", "account", "expired", "state", "invalid_client", "invalid_grant",
            "redirect_uri_mismatch", "unauthorized_client", "audience", "verify", "unverified",
        }
        code = error if error in allowed_errors else ""
        return HTMLResponse(login_page(code))

    @app.get("/auth/google")
    def google_start(request: Request):
        if not google_configured():
            return RedirectResponse("/login?error=config", status_code=302)
        state = secrets.token_urlsafe(32)
        target = redirect_uri(str(request.base_url))
        response = RedirectResponse(authorization_url(target, state), status_code=302)
        response.set_cookie(STATE_COOKIE, state, max_age=600, **cookie_flags(request))
        return response

    @app.get("/auth/google/callback")
    def google_callback(request: Request, code: str = "", state: str = ""):
        sent = request.cookies.get(STATE_COOKIE) or ""
        if not state or not sent or len(state) != len(sent) or not secrets.compare_digest(state, sent):
            return RedirectResponse("/login?error=state", status_code=302)
        if not google_configured():
            return RedirectResponse("/login?error=config", status_code=302)
        try:
            identity = exchange_code(code, redirect_uri(str(request.base_url)))
            email = verify_id_token(
                identity, google_certs(), _env("JOPS_GOOGLE_CLIENT_ID"), allowed_emails(),
            )
        except SignInFailed as exc:
            print(f"jops sign-in failed: {exc.code}", flush=True)
            response = RedirectResponse(f"/login?error={exc.code}", status_code=302)
            response.delete_cookie(STATE_COOKIE, path="/")
            return response
        except Exception as exc:
            print(f"jops sign-in failed: {type(exc).__name__}", flush=True)
            response = RedirectResponse("/login?error=verify", status_code=302)
            response.delete_cookie(STATE_COOKIE, path="/")
            return response
        if totp_enabled(fleet):
            response = RedirectResponse("/auth/totp", status_code=302)
            response.set_cookie(TOTP_PENDING_COOKIE, issue_totp_pending(fleet, email), max_age=300, **cookie_flags(request))
            response.delete_cookie(STATE_COOKIE, path="/")
            return response
        response = RedirectResponse(safe_next("/"), status_code=302)
        response.set_cookie(SESSION_COOKIE, issue_session(fleet, email), max_age=7 * 24 * 60 * 60, **cookie_flags(request))
        response.delete_cookie(STATE_COOKIE, path="/")
        return response

    @app.get("/auth/totp")
    def totp_challenge(request: Request, error: str = ""):
        email = read_totp_pending(fleet, request.cookies.get(TOTP_PENDING_COOKIE))
        if not email:
            return RedirectResponse("/login?error=expired", status_code=302)
        secret = fleet.get_secret("JOPS_TOTP_SECRET")
        enrolled = fleet.get_secret("JOPS_TOTP_ENROLLED")
        if not secret and enrolled:
            # Secret was deleted but enrollment already happened — block re-enrollment
            return RedirectResponse("/login?error=config", status_code=302)
        if not secret:
            # First-time enrollment: generate secret, store it, lock it
            from fleet.totp import generate_secret, provisioning_uri
            secret = generate_secret()
            fleet.put_secret("JOPS_TOTP_SECRET", secret)
            fleet.put_secret("JOPS_TOTP_ENROLLED", "1")
            uri = provisioning_uri(secret, email)
            return HTMLResponse(totp_page(enrolling=True, qr_uri=uri))
        allowed_errors = {"invalid", "expired"}
        return HTMLResponse(totp_page(error=error if error in allowed_errors else ""))

    @app.post("/auth/totp/verify")
    async def totp_verify(request: Request):
        email = read_totp_pending(fleet, request.cookies.get(TOTP_PENDING_COOKIE))
        if not email:
            return RedirectResponse("/login?error=expired", status_code=302)
        form = await request.form()
        code = str(form.get("code") or "").strip()
        secret = fleet.get_secret("JOPS_TOTP_SECRET")
        if not secret:
            return RedirectResponse("/login?error=config", status_code=302)
        from fleet.totp import verify
        if not verify(secret, code):
            return RedirectResponse("/auth/totp?error=invalid", status_code=302)
        response = RedirectResponse(safe_next("/"), status_code=302)
        response.set_cookie(SESSION_COOKIE, issue_session(fleet, email), max_age=7 * 24 * 60 * 60, **cookie_flags(request))
        response.delete_cookie(TOTP_PENDING_COOKIE, path="/")
        return response

    @app.get("/auth/logout")
    def logout():
        response = RedirectResponse("/login", status_code=302)
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(TOTP_PENDING_COOKIE, path="/")
        return response

    @app.get("/api/console")
    def console_snapshot(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from fleet.credentials import refresh
        refresh(fleet)
        return snapshot(fleet)

    @app.post("/api/console/credentials/refresh")
    def console_credentials_refresh(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from fleet.credentials import refresh
        refresh(fleet, force=True)
        return snapshot(fleet)

    @app.post("/api/console/skills")
    async def console_skill(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            if body.get("create"):
                create_skill(
                    fleet,
                    body.get("name") or "",
                    body.get("instructions") or "",
                    secrets=body.get("secrets") or {},
                    script=body.get("script") or "",
                )
            else:
                save_skill(fleet, body["name"], body.get("instructions") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return {"ok": True}

    @app.post("/api/console/skills/run")
    async def console_skill_run(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return run_skill_script(fleet, body.get("name") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/console/variables")
    async def console_variable_save(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            saved = upsert_variable(fleet, (body.get("key") or "").strip(), body.get("value") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if saved["key"] in {"ANTHROPIC_API_KEY", "SUPABASE_DB_URL", "GITHUB_TOKEN", "NETLIFY_TOKEN", "RENDER_TOKEN", "RENDER_SERVICE", "JARVIS_RENDER_SERVICE", "JARVIS_WORKER_SERVICE", "SLACK_BOT_TOKEN"}:
            from fleet.credentials import refresh
            refresh(fleet, force=True)
        return {"key": saved["key"], "conflict_warning": saved["conflict_warning"]}

    @app.delete("/api/console/variables/{key}")
    async def console_variable_delete(key: str, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            delete_variable(fleet, key)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return {"ok": True}

    @app.post("/api/console/agents")
    async def console_agent(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            saved = create_agent(fleet, body, replace=bool(body.get("replace")))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return saved

    @app.post("/api/console/sessions")
    async def console_session_create(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return create_chat_session(fleet, body.get("agent_id") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/console/sessions/{session_id}/agent")
    async def console_session_agent(session_id: int, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return set_session_agent(fleet, session_id, body.get("agent_id") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.delete("/api/console/sessions/{session_id}")
    async def console_session_delete(session_id: int, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            delete_chat_session(fleet, session_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return {"ok": True}

    @app.post("/api/console/sessions/{session_id}/messages")
    async def console_session_message(session_id: int, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return post_session_message(fleet, session_id, body.get("message") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/console/webhooks")
    async def console_webhook_create(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return create_webhook(fleet, body.get("name") or "", body.get("agent_id") or "", body.get("instructions") or "")
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/console/webhooks/{hook_id}")
    async def console_webhook_update(hook_id: str, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        try:
            return update_webhook(fleet, hook_id, body)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.delete("/api/console/webhooks/{hook_id}")
    async def console_webhook_delete(hook_id: str, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            delete_webhook(fleet, hook_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return {"ok": True}

    @app.post("/api/console/webhooks/{hook_id}/rotate")
    async def console_webhook_rotate(hook_id: str, request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        try:
            return rotate_token(fleet, hook_id)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/hooks/{hook_id}")
    async def hook_ingest(hook_id: str, request: Request):
        raw = await request.body()
        if len(raw) > body_limit():
            return JSONResponse({"error": "Event is too large."}, status_code=413)
        try:
            payload = json.loads(raw.decode() or "null")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse({"error": "The event has to be a JSON object."}, status_code=400)
        token = request.headers.get("x-webhook-token") or request.query_params.get("token") or ""
        status, body = receive(fleet, hook_id, token, payload)
        return JSONResponse(body, status_code=status)

    @app.post("/runs/coder")
    async def run_coder(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        return fleet.run_coder(int(body["issue_id"]))

    dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if (dist / "index.html").exists():
        def ui_or_login(request: Request, file: Path):
            if not console_allowed(request):
                return RedirectResponse("/login", status_code=302)
            return FileResponse(file)

        @app.get("/")
        def mission_control(request: Request):
            return ui_or_login(request, dist / "index.html")

        @app.get("/{full_path:path}")
        def mission_control_page(full_path: str, request: Request):
            if full_path == "health" or full_path.startswith("api/"):
                return JSONResponse({"error": "not found"}, status_code=404)
            candidate = (dist / full_path).resolve()
            if candidate.is_file() and dist.resolve() in candidate.parents:
                return ui_or_login(request, candidate)
            return ui_or_login(request, dist / "index.html")

    return app


def build_default_app() -> FastAPI:
    root = Path(__file__).resolve().parents[1]
    data = root / "data"
    data.mkdir(exist_ok=True)
    key = __import__("os").environ["JOPS_BOOTSTRAP_KEY"]
    fleet = Fleet(data / "jops.sqlite", key)
    token = __import__("os").environ.get("JOPS_INTAKE_TOKEN")
    if token:
        fleet.put_secret("intake_token", token)
    from fleet.core import fill_resolutions, resume_pytest_blocked, seed_apps, sync_production_checkout
    for app_id in seed_apps(fleet, root):
        print(f"[jops] {app_id} checkout", sync_production_checkout(fleet, app_id, data / "checkouts"))
    from fleet.watch import scrub_saved_threads, start_slack_watch
    scrub_saved_threads(fleet)
    start_slack_watch(fleet)
    __import__("threading").Thread(
        target=fill_resolutions, args=(fleet,), name="jops-resolutions", daemon=True,
    ).start()
    __import__("threading").Thread(
        target=resume_pytest_blocked, args=(fleet,), name="jops-coder-resume", daemon=True,
    ).start()
    return create_app(fleet)
