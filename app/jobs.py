"""Database-backed job claims, retry scheduling and review execution."""

from datetime import timedelta
import logging
from time import monotonic
from uuid import uuid4

from sqlalchemy import Engine, and_, or_, select, update
from sqlalchemy.orm import Session

from app.analysis import Candidate, static_findings, validated_findings
from app.config import Settings
from app.github import GitHubClient, ReviewError
from app.llm import ModelClient, Usage
from app.models import Finding, ReviewJob, utc_now
from app.retrieval import retrieve_context


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
LEASE_MINUTES = 15


def eligible(now):
    return or_(
        ReviewJob.status == "pending",
        and_(ReviewJob.status == "retry", ReviewJob.next_attempt_at <= now),
        and_(ReviewJob.status == "running", ReviewJob.lease_until <= now),
    )


def pending_ids(engine: Engine, limit: int = 50) -> list[str]:
    now = utc_now()
    with Session(engine) as session, session.begin():
        session.execute(update(ReviewJob).where(eligible(now), ReviewJob.attempts >= MAX_ATTEMPTS).values(status="failed", error="Retry budget exhausted", completed_at=now, lease_id=None, lease_until=None))
        return list(session.scalars(select(ReviewJob.id).where(eligible(now), ReviewJob.attempts < MAX_ATTEMPTS).order_by(ReviewJob.created_at).limit(limit)))


def claim_job(engine: Engine, job_id: str) -> ReviewJob | None:
    now = utc_now()
    with Session(engine, expire_on_commit=False) as session, session.begin():
        result = session.execute(update(ReviewJob).where(ReviewJob.id == job_id, eligible(now), ReviewJob.attempts < MAX_ATTEMPTS).values(status="running", attempts=ReviewJob.attempts + 1, lease_id=str(uuid4()), lease_until=now + timedelta(minutes=LEASE_MINUTES), error=None).returning(ReviewJob))
        return result.scalar_one_or_none()


class LeaseLost(Exception):
    pass


def _owned_update(session: Session, job: ReviewJob, **values):
    statement = update(ReviewJob).where(ReviewJob.id == job.id, ReviewJob.lease_id == job.lease_id, ReviewJob.status == "running", ReviewJob.lease_until > utc_now()).values(**values)
    if session.execute(statement).rowcount != 1:
        raise LeaseLost(job.id)


def _usage_columns(usage: Usage, settings: Settings) -> dict:
    return {
        "input_tokens": ReviewJob.input_tokens + usage.input_tokens,
        "output_tokens": ReviewJob.output_tokens + usage.output_tokens,
        "embedding_tokens": ReviewJob.embedding_tokens + usage.embedding_tokens,
        "cost": ReviewJob.cost + usage.cost(settings),
    }


def record_analysis(engine: Engine, job: ReviewJob, findings: list[Candidate], files: int, usage: Usage, settings: Settings):
    with Session(engine) as session, session.begin():
        _owned_update(session, job, analysis_ready=True, analyzed_files=files, **_usage_columns(usage, settings))
        for finding in findings:
            session.add(Finding(job_id=job.id, fingerprint=finding.fingerprint, **finding.model_dump()))


def stored_findings(engine: Engine, job_id: str) -> list[Candidate]:
    with Session(engine) as session:
        rows = list(session.scalars(select(Finding).where(Finding.job_id == job_id)))
        return [Candidate.model_validate(row, from_attributes=True) for row in rows]


def current_revision(pr: dict, job: ReviewJob) -> bool:
    return pr.get("state") == "open" and not pr.get("draft") and pr["head"]["sha"] == job.head_sha and pr["base"]["sha"] == job.base_sha


def finish(engine: Engine, job: ReviewJob, status: str, started: float, **values):
    with Session(engine) as session, session.begin():
        _owned_update(session, job, status=status, completed_at=utc_now(), duration_ms=ReviewJob.duration_ms + int((monotonic() - started) * 1000), lease_id=None, lease_until=None, **values)


def retry_or_fail(engine: Engine, job: ReviewJob, error: ReviewError, started: float, usage: Usage, settings: Settings):
    retry = error.retryable and job.attempts < MAX_ATTEMPTS
    delay = max(error.retry_after, min(600, 10 * 2 ** job.attempts))
    with Session(engine) as session, session.begin():
        _owned_update(session, job, status="retry" if retry else "failed", next_attempt_at=utc_now() + timedelta(seconds=delay) if retry else None, completed_at=None if retry else utc_now(), error=str(error)[:300], lease_id=None, lease_until=None, duration_ms=ReviewJob.duration_ms + int((monotonic() - started) * 1000), **_usage_columns(usage, settings))


def process_job(engine: Engine, settings: Settings, job_id: str, github_factory=GitHubClient, model_factory=ModelClient) -> str:
    job = claim_job(engine, job_id)
    if job is None:
        return "skipped"
    started = monotonic()
    github = None
    model = None
    usage_recorded = False
    try:
        github = github_factory(settings, job.installation_id)
        if settings.publish_reviews and job.analysis_ready:
            existing = github.existing_review_id(job.repository, job.pr_number, job.id)
            if existing is not None:
                finish(engine, job, "completed", started, review_id=existing)
                return "completed"

        pr = github.pull_request(job.repository, job.pr_number)
        if not current_revision(pr, job):
            finish(engine, job, "stale", started)
            return "stale"

        if job.analysis_ready:
            findings = stored_findings(engine, job.id)
        else:
            head_repo = pr["head"]["repo"]["full_name"]
            files = github.changed_files(job.repository, job.pr_number, head_repo, settings.max_files)
            model = model_factory(settings)
            additional = github.context_files(head_repo, job.head_sha, {file.path for file in files}, settings.max_repo_files) if files else {}
            context = retrieve_context(engine, job, files, additional, model)
            static = [finding for file in files for finding in static_findings(file)]
            ai = model.review(files, context, static) if files else []
            findings = validated_findings(static + ai, files, settings.max_comments)
            record_analysis(engine, job, findings, len(files), model.usage, settings)
            usage_recorded = True

        review_id = None
        if settings.publish_reviews and findings:
            # Check the revision and reclaim a previously committed remote review before posting.
            if not current_revision(github.pull_request(job.repository, job.pr_number), job):
                finish(engine, job, "stale", started)
                return "stale"
            with Session(engine) as session, session.begin():
                _owned_update(session, job, lease_until=utc_now() + timedelta(minutes=LEASE_MINUTES))
            review_id = github.existing_review_id(job.repository, job.pr_number, job.id)
            if review_id is None:
                review_id = github.publish(job.repository, job.pr_number, job.head_sha, job.id, findings)
        finish(engine, job, "completed", started, review_id=review_id)
        return "completed"
    except LeaseLost:
        return "skipped"
    except Exception as exc:
        if isinstance(exc, ReviewError):
            error = exc
        else:
            logger.exception("Unexpected failure processing review %s", job.id)
            error = ReviewError("Unexpected review processing failure")
        try:
            retry_or_fail(engine, job, error, started, model.usage if model and not usage_recorded else Usage(), settings)
        except LeaseLost:
            return "skipped"
        return "failed" if not error.retryable or job.attempts >= MAX_ATTEMPTS else "retry"
    finally:
        if model:
            model.close()
        if github:
            github.close()
