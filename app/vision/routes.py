"""Officer-only assessment, label review, and training readiness endpoints."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from . import service
from ..db import get_conn


def make_router(officer_ok, officer_actor):
    router = APIRouter()

    def authorize(request, token):
        if not officer_ok(request, token):
            raise HTTPException(403, "Officer sign-in required")

    def fetch_assessment(code):
        conn = get_conn()
        try:
            row = conn.execute("SELECT a.*, t.photo_path FROM photo_assessments a "
                "JOIN tickets t ON t.code=a.ticket_code WHERE a.ticket_code=?", (code,)).fetchone()
            if not row:
                raise HTTPException(404, "This report has no photo assessment")
            result = dict(row)
            result["prediction"] = json.loads(result["prediction"]) if result["prediction"] else None
            return result
        finally:
            conn.close()

    @router.get("/api/vision/config")
    def public_config():
        return {"enabled": service.backend() in {"local", "ollama"}}

    @router.get("/api/vision/readiness")
    def readiness(request: Request, token: str = ""):
        authorize(request, token)
        return {**service.readiness(), "labels": service.LABELS, "backend": service.backend()}

    @router.get("/api/queue/{code}/photo-assessment")
    def assessment(code: str, request: Request, token: str = ""):
        authorize(request, token)
        return fetch_assessment(code)

    @router.post("/api/queue/{code}/photo-assessment")
    def retry(code: str, request: Request, background: BackgroundTasks, token: str = Form("")):
        authorize(request, token)
        if service.backend() not in {"local", "ollama"}:
            raise HTTPException(409, "Photo AI is not configured. Officers can still label photos for training.")
        row = fetch_assessment(code)
        # Conditional update prevents concurrent officers from queuing the same work.
        conn = get_conn()
        try:
            changed = conn.execute("UPDATE photo_assessments SET state='pending', updated_at=? "
                "WHERE ticket_code=? AND state!='ready' AND "
                "(state NOT IN ('pending','processing') OR updated_at<?) RETURNING ticket_code",
                (service.now(), code, (datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat())).fetchone()
            conn.commit()
        finally:
            conn.close()
        if changed:
            background.add_task(service.run_assessment, code)
        return {"state": "pending" if changed else row["state"]}

    @router.post("/api/queue/{code}/photo-review")
    def review(code: str, request: Request, token: str = Form(""),
               label: str = Form(...), approve_training: bool = Form(False),
               incident_group: str = Form("")):
        authorize(request, token)
        row = fetch_assessment(code)
        if label not in service.LABELS:
            raise HTTPException(400, "Choose a valid damage type")
        group = incident_group.strip()
        if len(group) > 100:
            raise HTTPException(400, "Incident group is too long")
        if approve_training and (not row["training_consent"] or label == "unclear" or not group):
            raise HTTPException(400, "Training requires student consent, a clear label, and an incident group")
        conn = get_conn()
        try:
            conn.execute("""UPDATE photo_assessments SET reviewed_label=?, training_approved=?,
                incident_group=?, reviewed_by=?, reviewed_at=?, updated_at=? WHERE ticket_code=?""",
                (label, int(approve_training), group, officer_actor(request), service.now(), service.now(), code))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True}

    return router
