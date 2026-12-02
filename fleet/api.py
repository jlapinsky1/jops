"""HTTP surface. The intake token is checked against the secret store, not a file."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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

    @app.post("/runs/coder")
    async def run_coder(request: Request):
        if not authorized(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        body = await request.json()
        return fleet.run_coder(int(body["issue_id"]))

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
    return create_app(fleet)
