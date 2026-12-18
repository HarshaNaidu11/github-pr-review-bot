"""Exercise the isolated CI Compose deployment without live GitHub credentials."""

import hashlib
import hmac
import json
import os
import time
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    base_url = os.getenv("SMOKE_BASE_URL", "http://127.0.0.1:8000")
    secret = os.environ["GITHUB_WEBHOOK_SECRET"].encode()
    auth = {"Authorization": "Bearer " + os.environ["DASHBOARD_TOKEN"]}

    def request(path, body=None, headers=None):
        with urlopen(Request(base_url + path, data=body, headers=headers or {}), timeout=10) as response:
            return response.status, json.load(response)

    assert request("/health")[1]["status"] == "ok"
    stats = request("/api/stats", headers=auth)[1]
    assert stats["completed"] >= 12, "PostgreSQL demo reviews failed"
    head = hashlib.sha1(uuid4().bytes).hexdigest()
    payload = json.dumps({
        "action": "opened", "installation": {"id": 999},
        "repository": {"id": 999, "full_name": "ci/synthetic"},
        "pull_request": {"number": 1, "head": {"sha": head}, "base": {"sha": "b" * 40}},
    }).encode()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": str(uuid4()),
        "X-Hub-Signature-256": "sha256=" + hmac.new(secret, payload, hashlib.sha256).hexdigest(),
    }
    status, accepted = request("/webhooks/github", payload, headers)
    assert status == 202
    job_id = accepted["job_id"]
    status, duplicate = request("/webhooks/github", payload, headers)
    assert status == 200 and duplicate["job_id"] == job_id

    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        job = request(f"/api/reviews/{job_id}", headers=auth)[1]
        if job["status"] == "failed":
            assert job["error"] == "GitHub App credentials are missing", job["error"]
            assert job["attempts"] == 1
            print("Compose smoke test passed: PostgreSQL, signed webhooks, deduplication and Redis/Celery dispatch.")
            return
        if job["status"] in {"completed", "stale"}:
            raise AssertionError(f"Unexpected synthetic job state: {job['status']}")
        time.sleep(2)
    raise TimeoutError("Celery did not process the signed synthetic webhook")


if __name__ == "__main__":
    main()
