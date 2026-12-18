from contextlib import asynccontextmanager
import hmac
import json
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from typing import Literal

from app.config import Settings
from app.database import database_engine, initialize_database
from app.models import Finding, ReviewJob
from app.webhooks import REVIEW_ACTIONS, PullRequestEvent, accept_delivery, valid_signature


logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    engine = database_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await run_in_threadpool(initialize_database, engine)
        try:
            yield
        finally:
            await run_in_threadpool(engine.dispose)

    app = FastAPI(title="PR Review Bot", version="1.0.0", lifespan=lifespan)
    app.state.engine = engine

    @app.get("/health")
    def health():
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            raise HTTPException(503, "Database unavailable") from None
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    def dashboard():
        return FileResponse(Path(__file__).parent / "dashboard.html")

    def authorize(authorization: str | None = Header(default=None)):
        expected = f"Bearer {settings.dashboard_token}"
        if not settings.dashboard_token or not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
            raise HTTPException(401, "Dashboard token required")

    def job_summary(job: ReviewJob) -> dict:
        return {key: getattr(job, key) for key in ("id", "repository", "pr_number", "head_sha", "status", "attempts", "created_at", "completed_at", "error", "review_id", "analyzed_files", "input_tokens", "output_tokens", "embedding_tokens", "cost", "duration_ms")}

    @app.get("/api/reviews", dependencies=[Depends(authorize)])
    def reviews():
        with Session(engine) as session:
            jobs = session.scalars(select(ReviewJob).order_by(ReviewJob.created_at.desc()).limit(100)).all()
            return [job_summary(job) for job in jobs]

    @app.get("/api/reviews/{job_id}", dependencies=[Depends(authorize)])
    def review(job_id: str):
        with Session(engine) as session:
            job = session.get(ReviewJob, job_id)
            if job is None:
                raise HTTPException(404, "Review not found")
            findings = session.scalars(select(Finding).where(Finding.job_id == job_id)).all()
            return {**job_summary(job), "findings": [{key: getattr(finding, key) for key in ("id", "path", "line", "category", "severity", "title", "explanation", "suggestion", "evidence", "source", "confidence", "feedback")} for finding in findings]}

    class FeedbackInput(BaseModel):
        disposition: Literal["true_positive", "false_positive", "unreviewed"]

    @app.post("/api/findings/{finding_id}/feedback", dependencies=[Depends(authorize)])
    def feedback(finding_id: str, payload: FeedbackInput):
        with Session(engine) as session, session.begin():
            finding = session.get(Finding, finding_id)
            if finding is None:
                raise HTTPException(404, "Finding not found")
            finding.feedback = None if payload.disposition == "unreviewed" else payload.disposition
        return {"status": "saved"}

    @app.get("/api/stats", dependencies=[Depends(authorize)])
    def stats():
        with Session(engine) as session:
            total = session.scalar(select(func.count()).select_from(ReviewJob))
            completed = session.scalar(select(func.count()).select_from(ReviewJob).where(ReviewJob.status == "completed"))
            findings = session.scalar(select(func.count()).select_from(Finding))
            tp = session.scalar(select(func.count()).select_from(Finding).where(Finding.feedback == "true_positive"))
            fp = session.scalar(select(func.count()).select_from(Finding).where(Finding.feedback == "false_positive"))
            cost = session.scalar(select(func.coalesce(func.sum(ReviewJob.cost), 0)))
            return {"total": total, "completed": completed, "findings": findings, "true_positive": tp, "false_positive": fp, "precision": tp / (tp + fp) if tp + fp else None, "cost": cost}

    @app.get("/metrics", dependencies=[Depends(authorize)], include_in_schema=False)
    def metrics():
        with Session(engine) as session:
            rows = session.execute(select(ReviewJob.status, func.count()).group_by(ReviewJob.status))
            lines = ["# HELP reviewbot_jobs Review job count by status", "# TYPE reviewbot_jobs gauge"]
            lines.extend(f'reviewbot_jobs{{status="{status}"}} {count}' for status, count in rows)
            for column in ("input_tokens", "output_tokens", "embedding_tokens", "cost", "duration_ms"):
                value = session.scalar(select(func.coalesce(func.sum(getattr(ReviewJob, column)), 0)))
                lines.extend([f"# TYPE reviewbot_{column}_total gauge", f"reviewbot_{column}_total {value}"])
            return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")

    @app.post("/webhooks/github")
    async def github_webhook(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > settings.max_webhook_bytes:
                raise HTTPException(413, "Webhook payload too large")

        if not valid_signature(bytes(body), settings.webhook_secret, request.headers.get("X-Hub-Signature-256")):
            raise HTTPException(403, "Invalid webhook signature")

        event_type = request.headers.get("X-GitHub-Event")
        if event_type == "ping":
            return {"status": "pong"}
        if event_type != "pull_request":
            return {"status": "ignored"}

        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            raise HTTPException(400, "Invalid JSON") from None
        if not isinstance(payload, dict):
            raise HTTPException(400, "Invalid webhook payload")
        action = payload.get("action")
        if not isinstance(action, str) or action not in REVIEW_ACTIONS:
            return {"status": "ignored"}

        delivery_id = request.headers.get("X-GitHub-Delivery", "")
        if not delivery_id or len(delivery_id) > 128:
            raise HTTPException(400, "Missing or invalid delivery identifier")
        try:
            event = PullRequestEvent.model_validate(payload)
        except ValidationError:
            raise HTTPException(422, "Invalid pull request event") from None
        if event.pull_request.draft:
            return {"status": "ignored"}

        try:
            job_id, created = await run_in_threadpool(accept_delivery, engine, delivery_id, event)
        except SQLAlchemyError:
            logger.exception("Could not persist GitHub delivery")
            raise HTTPException(503, "Unable to store webhook") from None

        return JSONResponse(
            status_code=202 if created else 200,
            content={"status": "pending" if created else "already_accepted", "job_id": job_id},
        )

    return app
