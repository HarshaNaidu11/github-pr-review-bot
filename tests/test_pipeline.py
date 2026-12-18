from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.analysis import parse_added_lines
from app.config import Settings
from app.database import database_engine, initialize_database
from app.demo import CASES, DemoGitHub
from app.github import GitHubClient, ReviewError
from app.jobs import claim_job, process_job, stored_findings
from app.llm import ModelClient
from app.main import create_app
from app.models import CodeChunk, Finding, ReviewJob, utc_now
from app.webhooks import PullRequestEvent, accept_delivery


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        db = Path(self.directory.name) / "test.db"
        self.settings = Settings("secret", f"sqlite:///{db.as_posix()}", dashboard_token="dashboard", publish_reviews=True)
        self.engine = database_engine(self.settings)
        initialize_database(self.engine)
        self.addCleanup(self.engine.dispose)
        self.case = CASES[0]
        event = PullRequestEvent.model_validate({"action": "opened", "installation": {"id": 1}, "repository": {"id": 2, "full_name": "demo/test"}, "pull_request": {"number": 1, "head": {"sha": self.case.revision}, "base": {"sha": "b" * 40}}})
        self.job_id, _ = accept_delivery(self.engine, "test-delivery", event)

    def test_static_pipeline_and_feedback(self):
        github = DemoGitHub(self.case)
        self.assertEqual(process_job(self.engine, self.settings, self.job_id, github_factory=lambda *_: github), "completed")
        self.assertEqual(process_job(self.engine, self.settings, self.job_id, github_factory=lambda *_: github), "skipped")
        self.assertEqual(len(github.reviews), 1)
        findings = stored_findings(self.engine, self.job_id)
        self.assertEqual([(finding.path, finding.line) for finding in findings], [("calculator.py", 2)])
        with Session(self.engine) as session:
            row = session.scalar(select(Finding).where(Finding.job_id == self.job_id))
            finding_id = row.id
            self.assertTrue(list(session.scalars(select(CodeChunk).where(CodeChunk.repository_id == 2))))
        with TestClient(create_app(self.settings)) as client:
            self.assertEqual(client.get("/api/reviews").status_code, 401)
            header = {"Authorization": "Bearer dashboard"}
            self.assertEqual(client.get("/").status_code, 200)
            result = client.get(f"/api/reviews/{self.job_id}", headers=header)
            self.assertEqual(result.json()["review_id"], 1001)
            self.assertEqual(client.post(f"/api/findings/{finding_id}/feedback", headers=header, json={"disposition": "true_positive"}).status_code, 200)
            self.assertEqual(client.get("/api/stats", headers=header).json()["precision"], 1.0)

    def test_model_and_embeddings_contract(self):
        configured = replace(self.settings, llm_model="model", embedding_model="embedding", input_cost_per_million=2, output_cost_per_million=4)
        calls = []
        def handler(request):
            data = json.loads(request.content)
            calls.append(request.url.path)
            if request.url.path.endswith("/embeddings"):
                return httpx.Response(200, json={"data": [{**({"index": index} if index else {}), "embedding": [1.0, 0.1]} for index in range(len(data["input"]))], "usage": {"total_tokens": 10}})
            self.assertIn("retrieved_repository_context", data["messages"][1]["content"])
            finding = {"path": "calculator.py", "line": 999, "title": "Invalid location", "category": "correctness", "severity": "high", "confidence": 0.99, "explanation": "Example", "suggestion": "Fix"}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"findings": [finding]})}}], "usage": {"prompt_tokens": 100, "completion_tokens": 30}})
        model = ModelClient(configured, httpx.Client(base_url="https://model.test/v1/", transport=httpx.MockTransport(handler)))
        github = DemoGitHub(self.case)
        self.assertEqual(process_job(self.engine, configured, self.job_id, github_factory=lambda *_: github, model_factory=lambda *_: model), "completed")
        self.assertEqual(len(stored_findings(self.engine, self.job_id)), 1)
        with Session(self.engine) as session:
            job = session.get(ReviewJob, self.job_id)
            self.assertEqual(job.input_tokens, 100)
            self.assertEqual(job.output_tokens, 30)
            self.assertEqual(job.embedding_tokens, 20)
            self.assertAlmostEqual(job.cost, 0.00032)
        self.assertIn("/v1/chat/completions", calls)

    def test_native_gemini_contract(self):
        configured = replace(self.settings, llm_base_url="https://generativelanguage.googleapis.com/v1beta/openai/", llm_model="gemini-test", embedding_model="gemini-embedding-test")
        def handler(request):
            data = json.loads(request.content)
            if request.url.path.endswith(":batchEmbedContents"):
                return httpx.Response(200, json={"embeddings": [{"values": [0.2, 0.9]} for _ in data["requests"]]})
            self.assertTrue(request.url.path.endswith(":generateContent"))
            self.assertEqual(data["generationConfig"]["responseMimeType"], "application/json")
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"thought": True, "text": "internal"}, {"text": '{"findings": []}'}]}}], "usageMetadata": {"promptTokenCount": 92, "candidatesTokenCount": 12, "thoughtsTokenCount": 16}})
        model = ModelClient(configured, httpx.Client(base_url="https://model.test/v1beta/", transport=httpx.MockTransport(handler)))
        github = DemoGitHub(self.case)
        self.assertEqual(process_job(self.engine, configured, self.job_id, github_factory=lambda *_: github, model_factory=lambda *_: model), "completed")
        with Session(self.engine) as session:
            job = session.get(ReviewJob, self.job_id)
            self.assertEqual(job.input_tokens, 92)
            self.assertEqual(job.output_tokens, 28)
            self.assertEqual(job.embedding_tokens, 0)

    def test_reconcile_lost_publish_response(self):
        class LostResponseGitHub(DemoGitHub):
            def publish(self, *args):
                super().publish(*args)
                raise ReviewError("Response lost")
        github = LostResponseGitHub(self.case)
        self.assertEqual(process_job(self.engine, self.settings, self.job_id, github_factory=lambda *_: github), "retry")
        with Session(self.engine) as session, session.begin():
            session.execute(update(ReviewJob).where(ReviewJob.id == self.job_id).values(next_attempt_at=utc_now() - timedelta(seconds=1)))
        self.assertEqual(process_job(self.engine, self.settings, self.job_id, github_factory=lambda *_: github), "completed")
        self.assertEqual(len(github.reviews), 1)
        with Session(self.engine) as session:
            self.assertEqual(session.get(ReviewJob, self.job_id).attempts, 2)

    def test_claim_is_exclusive(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: claim_job(self.engine, self.job_id), range(4)))
        self.assertEqual(sum(claim is not None for claim in claims), 1)

    def test_stale_revision(self):
        class StaleGitHub(DemoGitHub):
            def pull_request(self, *args):
                pr = super().pull_request(*args)
                pr["head"]["sha"] = "z" * 40
                return pr
        github = StaleGitHub(self.case)
        self.assertEqual(process_job(self.engine, self.settings, self.job_id, github_factory=lambda *_: github), "stale")
        self.assertFalse(github.reviews)

    def test_git_diff_line_mapping(self):
        patch = "@@ -1,3 +1,4 @@\n a\n-old\n+new\n+extra\n z\n@@ -12 +13 @@\n-removed\n+updated\n\\ No newline at end of file"
        self.assertEqual(parse_added_lines(patch), {2: "new", 3: "extra", 13: "updated"})

    def test_github_inline_review_contract(self):
        requests = []
        def handler(request):
            requests.append(request)
            return httpx.Response(200, json={"id": 42})
        settings = replace(self.settings, github_token="fake-token")
        client = GitHubClient(settings, 1, httpx.Client(base_url="https://github.test", transport=httpx.MockTransport(handler)))
        from app.analysis import static_findings
        result = client.publish("demo/test", 1, self.case.revision, self.job_id, static_findings(self.case.change))
        self.assertEqual(result, 42)
        data = json.loads(requests[0].content)
        self.assertEqual(data["comments"][0]["side"], "RIGHT")
        self.assertEqual(data["comments"][0]["line"], 2)
        self.assertEqual(data["commit_id"], self.case.revision)
        client.close()

    def test_github_app_installation_authentication(self):
        try:
            import jwt
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa
        except ImportError:
            self.skipTest("GitHub App signing dependency not installed")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key_path = Path(self.directory.name) / "app.pem"
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        requests = []
        def handler(request):
            requests.append(request)
            authorization = request.headers["Authorization"].removeprefix("Bearer ")
            if request.url.path == "/app/installations/1/access_tokens":
                claims = jwt.decode(authorization, key.public_key(), algorithms=["RS256"])
                self.assertEqual(claims["iss"], "1234")
                return httpx.Response(201, json={"token": "installation-token"})
            self.assertEqual(authorization, "installation-token")
            return httpx.Response(200, json={"state": "open"})
        settings = replace(self.settings, github_app_id="1234", github_private_key_path=str(key_path))
        github = GitHubClient(settings, 1, httpx.Client(base_url="https://github.test", transport=httpx.MockTransport(handler)))
        self.assertEqual(github.pull_request("demo/test", 1), {"state": "open"})
        self.assertEqual(len(requests), 2)
        github.close()
