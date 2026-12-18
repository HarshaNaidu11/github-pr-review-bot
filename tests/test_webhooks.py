from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.main import create_app
from app.models import ReviewJob, WebhookDelivery


SECRET = "test-secret"


def payload(head="a" * 40, draft=False, action="opened"):
    return {
        "action": action,
        "installation": {"id": 5_000_000_000},
        "repository": {"id": 6_000_000_000, "full_name": "example/review-demo"},
        "pull_request": {"number": 7, "draft": draft, "head": {"sha": head}, "base": {"sha": "b" * 40}},
    }


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        database = Path(self.directory.name) / "test.db"
        self.app = create_app(Settings(SECRET, f"sqlite:///{database.as_posix()}", 2048))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def send(self, data, delivery="delivery-1", secret=SECRET, event="pull_request"):
        body = json.dumps(data).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.client.post("/webhooks/github", content=body, headers={
            "X-Hub-Signature-256": signature, "X-GitHub-Delivery": delivery, "X-GitHub-Event": event,
        })

    def counts(self):
        with Session(self.app.state.engine) as session:
            return (
                session.scalar(select(func.count()).select_from(ReviewJob)),
                session.scalar(select(func.count()).select_from(WebhookDelivery)),
            )

    def test_accept_and_deduplicate(self):
        first = self.send(payload())
        repeated = self.send(payload())
        second_delivery = self.send(payload(), delivery="delivery-2")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(second_delivery.status_code, 200)
        self.assertEqual(first.json()["job_id"], second_delivery.json()["job_id"])
        self.assertEqual(self.counts(), (1, 2))

    def test_new_revision(self):
        self.send(payload())
        result = self.send(payload(head="c" * 40, action="synchronize"), delivery="delivery-2")
        self.assertEqual(result.status_code, 202)
        self.assertEqual(self.counts(), (2, 2))

    def test_concurrent_deliveries(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda n: self.send(payload(), delivery=f"delivery-{n}"), range(4)))
        self.assertEqual(sorted(response.status_code for response in responses), [200, 200, 200, 202])
        self.assertEqual(self.counts(), (1, 4))

    def test_signature_rejected(self):
        self.assertEqual(self.send(payload(), secret="incorrect").status_code, 403)
        self.assertEqual(self.counts(), (0, 0))

    def test_ignored_events_and_drafts(self):
        self.assertEqual(self.send(payload(draft=True)).json(), {"status": "ignored"})
        self.assertEqual(self.send(payload(action="closed")).status_code, 200)
        self.assertEqual(self.send({}, event="ping").json(), {"status": "pong"})
        self.assertEqual(self.counts(), (0, 0))

    def test_malformed_and_oversized_events(self):
        self.assertEqual(self.send({"action": "opened"}).status_code, 422)
        self.assertEqual(self.send({"data": "x" * 3000}).status_code, 413)
        self.assertEqual(self.counts(), (0, 0))

    def test_health(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})


if __name__ == "__main__":
    unittest.main()
