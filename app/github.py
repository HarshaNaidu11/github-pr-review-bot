"""GitHub App authentication, bounded repository reads and review publishing."""

from base64 import b64decode
from pathlib import Path, PurePosixPath
import time

import httpx

from app.analysis import ChangedFile, Candidate
from app.config import Settings


SOURCE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx"}
SKIP_PARTS = {"node_modules", "vendor", "dist", "build", ".git", ".venv", "__pycache__"}


class ReviewError(Exception):
    def __init__(self, message: str, retryable: bool = True, retry_after: int = 0):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after = retry_after


def acceptable_path(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return PurePosixPath(path).suffix in SOURCE_EXTENSIONS and not any(part in SKIP_PARTS or part.startswith(".") for part in parts)


class GitHubClient:
    def __init__(self, settings: Settings, installation_id: int, client: httpx.Client | None = None):
        self.settings = settings
        self.installation_id = installation_id
        self.http = client or httpx.Client(base_url="https://api.github.com", timeout=15, headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
        self.token = settings.github_token

    def _installation_token(self) -> str:
        if self.token:
            return self.token
        if not self.settings.github_app_id or not self.settings.github_private_key_path:
            raise ReviewError("GitHub App credentials are missing", retryable=False)
        try:
            import jwt
            private_key = Path(self.settings.github_private_key_path).read_text(encoding="utf-8")
            now = int(time.time())
            app_token = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.settings.github_app_id}, private_key, algorithm="RS256")
        except (OSError, ValueError, ImportError):
            raise ReviewError("GitHub App private key could not be loaded", retryable=False) from None
        response = self._request("POST", f"/app/installations/{self.installation_id}/access_tokens", token=app_token)
        self.token = response["token"]
        return self.token

    def _request(self, method: str, path: str, *, token: str | None = None, **kwargs):
        try:
            response = self.http.request(method, path, headers={"Authorization": f"Bearer {token or self._installation_token()}"}, **kwargs)
        except httpx.RequestError:
            raise ReviewError("GitHub connection failed") from None
        if response.status_code >= 400:
            limited = response.status_code == 429 or (response.status_code == 403 and (response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get("Retry-After")))
            retry_after = response.headers.get("Retry-After", "0")
            wait = int(retry_after) if retry_after.isdigit() else 0
            reset = response.headers.get("X-RateLimit-Reset", "0")
            if limited and reset.isdigit():
                wait = max(wait, int(reset) - int(time.time()))
            raise ReviewError(f"GitHub request returned {response.status_code}", retryable=bool(limited or response.status_code >= 500), retry_after=wait)
        return response.json()

    def pull_request(self, repo: str, number: int) -> dict:
        return self._request("GET", f"/repos/{repo}/pulls/{number}")

    def _pages(self, route: str, max_pages: int = 10):
        for page in range(1, max_pages + 1):
            data = self._request("GET", route, params={"per_page": 100, "page": page})
            yield from data
            if len(data) < 100:
                break

    def _blob(self, repo: str, sha: str) -> str:
        try:
            data = self._request("GET", f"/repos/{repo}/git/blobs/{sha}")
        except ReviewError as error:
            if not error.retryable and "404" in str(error):
                return ""
            raise
        if data.get("encoding") != "base64" or data.get("size", 0) > 100000:
            return ""
        try:
            return b64decode(data["content"]).decode("utf-8")
        except (UnicodeError, ValueError):
            return ""

    def changed_files(self, repo: str, number: int, head_repo: str, limit: int) -> list[ChangedFile]:
        result = []
        for data in self._pages(f"/repos/{repo}/pulls/{number}/files", max_pages=3):
            path = data["filename"]
            if data["status"] == "removed" or not acceptable_path(path) or not data.get("patch"):
                continue
            content = self._blob(head_repo, data["sha"])
            result.append(ChangedFile(path=path, status=data["status"], patch=data["patch"], content=content))
            if len(result) >= limit:
                break
        return result

    def context_files(self, repo: str, revision: str, changed_paths: set[str], limit: int) -> dict[str, str]:
        if not limit:
            return {}
        tree = self._request("GET", f"/repos/{repo}/git/trees/{revision}", params={"recursive": 1})
        candidates = [item for item in tree.get("tree", []) if item.get("type") == "blob" and item.get("size", 0) <= 100000 and acceptable_path(item["path"]) and item["path"] not in changed_paths]
        directories = {str(PurePosixPath(path).parent) for path in changed_paths}
        candidates.sort(key=lambda item: (str(PurePosixPath(item["path"]).parent) not in directories, item["path"]))
        return {item["path"]: self._blob(repo, item["sha"]) for item in candidates[:limit]}

    def existing_review_id(self, repo: str, number: int, job_id: str) -> int | None:
        marker = f"<!-- reviewbot:{job_id} -->"
        for review in self._pages(f"/repos/{repo}/pulls/{number}/reviews", max_pages=30):
            if marker in (review.get("body") or "") and review.get("state") != "DISMISSED":
                return review["id"]
        return None

    def publish(self, repo: str, number: int, head_sha: str, job_id: str, findings: list[Candidate]) -> int:
        comments = [
            {"path": finding.path, "line": finding.line, "side": "RIGHT", "body": f"**{finding.severity.upper()}: {finding.title}**\n\n{finding.explanation}\n\nSuggested fix: {finding.suggestion}"}
            for finding in findings
        ]
        body = f"Automated review found {len(comments)} actionable issue(s) in the analyzed changes.\n\n<!-- reviewbot:{job_id} -->"
        review = self._request("POST", f"/repos/{repo}/pulls/{number}/reviews", json={"commit_id": head_sha, "event": "COMMENT", "body": body, "comments": comments})
        return review["id"]

    def close(self):
        self.http.close()
