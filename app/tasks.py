"""Celery entry points. PostgreSQL remains the durable source of truth."""

from celery import Celery
from redis import Redis
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import database_engine
from app.jobs import pending_ids, process_job
from app.models import ReviewJob


settings = Settings.from_env()
engine = database_engine(settings)
celery = Celery("reviewbot", broker=settings.redis_url)
celery.conf.update(
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=720,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 1200},
    beat_schedule={"dispatch-pending-review-jobs": {"task": "reviewbot.dispatch", "schedule": 5.0}},
)


@celery.task(name="reviewbot.dispatch")
def dispatch():
    with Redis.from_url(settings.redis_url) as redis:
        for job_id in pending_ids(engine):
            key = f"reviewbot:dispatch:{job_id}"
            if redis.set(key, "1", nx=True, ex=90):
                try:
                    review.delay(job_id)
                except Exception:
                    redis.delete(key)
                    raise


@celery.task(name="reviewbot.review")
def review(job_id: str):
    with Session(engine) as session:
        job = session.get(ReviewJob, job_id)
        if job is None or job.status in {"completed", "failed", "stale"}:
            return "skipped"
        installation_id = job.installation_id
    # A shared fixed-window limiter avoids flooding GitHub and the model provider.
    with Redis.from_url(settings.redis_url) as redis:
        count = redis.eval("local n = redis.call('INCR', KEYS[1]); if n == 1 then redis.call('EXPIRE', KEYS[1], 60) end; return n", 1, f"reviewbot:rate:{installation_id}")
    if count > 10:
        return "rate-limited"
    return process_job(engine, settings, job_id)
