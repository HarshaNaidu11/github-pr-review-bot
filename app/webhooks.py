import hashlib
import hmac
from typing import Literal

from pydantic import BaseModel, Field, PositiveInt
from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models import ReviewJob, WebhookDelivery


REVIEW_ACTIONS = {"opened", "reopened", "synchronize", "ready_for_review"}


class Installation(BaseModel):
    id: PositiveInt


class Repository(BaseModel):
    id: PositiveInt
    full_name: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=300)


class Ref(BaseModel):
    sha: str = Field(pattern=r"^[a-f0-9]{40}$")


class PullRequest(BaseModel):
    number: PositiveInt
    draft: bool = False
    head: Ref
    base: Ref


class PullRequestEvent(BaseModel):
    action: Literal["opened", "reopened", "synchronize", "ready_for_review"]
    installation: Installation
    repository: Repository
    pull_request: PullRequest


def valid_signature(body: bytes, secret: str, signature: str | None) -> bool:
    if not signature or len(signature) != 71 or not signature.isascii():
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def accept_delivery(engine: Engine, delivery_id: str, event: PullRequestEvent) -> tuple[str, bool]:
    """Atomically save one delivery and one review job per PR revision."""
    request = event.pull_request
    identity = {
        "installation_id": event.installation.id,
        "repository_id": event.repository.id,
        "pr_number": request.number,
        "head_sha": request.head.sha,
        "base_sha": request.base.sha,
    }
    insert = sqlite_insert if engine.dialect.name == "sqlite" else postgres_insert
    with Session(engine) as session, session.begin():
        inserted_delivery = session.scalar(
            insert(WebhookDelivery).values(id=delivery_id)
            .on_conflict_do_nothing(index_elements=[WebhookDelivery.id])
            .returning(WebhookDelivery.id)
        )
        if inserted_delivery is None:
            job_id = session.scalar(select(WebhookDelivery.job_id).filter_by(id=delivery_id))
            return job_id, False

        job_id = session.scalar(
            insert(ReviewJob).values(**identity, repository=event.repository.full_name)
            .on_conflict_do_nothing(index_elements=list(identity))
            .returning(ReviewJob.id)
        )
        created = job_id is not None
        if not created:
            job_id = session.scalar(select(ReviewJob.id).filter_by(**identity))
        session.execute(update(WebhookDelivery).where(WebhookDelivery.id == delivery_id).values(job_id=job_id))
        return job_id, created
