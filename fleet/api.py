"""HTTP surface. The intake token is checked against the secret store, not a file."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from fleet.console import (
    add_message, compose_answer, create_agent, create_chat_session, create_skill,
    post_session_message, save_skill, set_session_agent, snapshot,
)
from fleet.skill_runner import run_skill_script
from fleet.vault import delete_variable, upsert_variable
from fleet.webhooks import body_limit, create_webhook, delete_webhook, receive, rotate_token, update_webhook
from fleet.core import Fleet

INTAKE_HEADER = "authorization"


def create_app(fleet: Fleet) -> FastAPI:
    app = FastAPI(title="JOPS")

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
            return JSONResponse({"error": "unauthorized"}, status_code=401)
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
        expected = fleet.get_secret("intake_token")
        if not expected:
            return True
        return request.headers.get(INTAKE_HEADER, "") == f"Bearer {expected}"

    @app.get("/api/console")
    def console_snapshot(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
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

    @app.post("/api/console/ask")
    async def console_ask(request: Request):
        if not console_allowed(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        scope = body.get("scope") or "all"
        question = (body.get("message") or "").strip()
        if not question:
            return JSONResponse({"error": "message is required"}, status_code=400)
        snap = snapshot(fleet)
        answer = compose_answer(snap, scope, question)
        add_message(fleet, scope, "user", question)
        saved = add_message(fleet, scope, "assistant", answer)
        return {"answer": answer, "message": saved, "source": "jops-records"}

    @app.post("/runs/coder")
    async def run_coder(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        return fleet.run_coder(int(body["issue_id"]))

    dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if (dist / "index.html").exists():
        assets = dist / "assets"
        if assets.exists():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/")
        def mission_control():
            return FileResponse(dist / "index.html")

        @app.get("/{full_path:path}")
        def mission_control_page(full_path: str):
            if full_path == "health" or full_path.startswith("api/"):
                return JSONResponse({"error": "not found"}, status_code=404)
            candidate = (dist / full_path).resolve()
            if candidate.is_file() and dist.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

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
    catalog = root / "fleet" / "catalogs" / "rivet.json"
    if catalog.exists():
        from fleet.core import seed_rivet
        seed_rivet(fleet, catalog, root / "skills")
        from fleet.core import sync_production_checkout
        sync_production_checkout(fleet, "rivet", data / "checkouts")
    return create_app(fleet)
