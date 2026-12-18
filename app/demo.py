"""Reproducible simulated GitHub reviews, suitable for local portfolio demos."""

import argparse
from dataclasses import dataclass, replace
from difflib import unified_diff
from hashlib import sha1
from dotenv import load_dotenv

from app.analysis import ChangedFile
from app.config import Settings
from app.database import database_engine, initialize_database
from app.jobs import process_job
from app.webhooks import PullRequestEvent, accept_delivery


@dataclass(frozen=True)
class Case:
    name: str
    path: str
    before: str
    after: str
    expected: tuple[int, ...]

    @property
    def change(self) -> ChangedFile:
        patch = "\n".join(unified_diff(self.before.splitlines(), self.after.splitlines(), fromfile="a/" + self.path, tofile="b/" + self.path, lineterm=""))
        return ChangedFile(self.path, "modified", patch, self.after)

    @property
    def revision(self) -> str:
        return sha1((self.name + self.after).encode()).hexdigest()


CASES = [
    Case("unsafe-eval", "calculator.py", "def calculate(value):\n    return int(value)\n", "def calculate(value):\n    return eval(value)\n", (2,)),
    Case("safe-int", "calculator.py", "def calculate(value):\n    return value\n", "def calculate(value):\n    return int(value)\n", ()),
    Case("sql-injection", "database.py", "def user(cursor, name):\n    return cursor.execute('SELECT * FROM users WHERE name = ?', (name,))\n", "def user(cursor, name):\n    return cursor.execute(f\"SELECT * FROM users WHERE name = '{name}'\")\n", (2,)),
    Case("bound-parameters", "database.py", "def user(cursor, name):\n    return cursor.execute('SELECT * FROM users')\n", "def user(cursor, name):\n    return cursor.execute('SELECT * FROM users WHERE name = ?', (name,))\n", ()),
    Case("shell-injection", "runner.py", "import subprocess\ndef run(name):\n    return subprocess.run(['echo', name])\n", "import subprocess\ndef run(name):\n    return subprocess.run(f'echo {name}', shell=True)\n", (3,)),
    Case("safe-process", "runner.py", "import subprocess\ndef run(name):\n    return name\n", "import subprocess\ndef run(name):\n    return subprocess.run(['echo', name], shell=False)\n", ()),
    Case("dynamic-exec", "script.py", "def run(script):\n    return script\n", "def run(script):\n    exec(script)\n", (2,)),
    Case("safe-constant", "script.py", "def run():\n    return 1\n", "def run():\n    return eval('2 + 2')\n", ()),
    Case("alias-shell", "jobs.py", "from subprocess import run as invoke\ndef job(name):\n    return invoke(['echo', name])\n", "from subprocess import run as invoke\ndef job(name):\n    return invoke('echo ' + name, shell=True)\n", (3,)),
    Case("unchanged-risk", "calculator.py", "def calculate(value):\n    return eval(value)\n\ndef other():\n    return 0\n", "def calculate(value):\n    return eval(value)\n\ndef other():\n    return 1\n", ()),
    Case("multiline-sql", "database.py", "def query(cursor, value):\n    return cursor.execute(\n        'SELECT 1'\n    )\n", "def query(cursor, value):\n    return cursor.execute(\n        f'SELECT {value}'\n    )\n", (3,)),
    Case("clean-refactor", "util.py", "def total(items):\n    result = 0\n    for item in items:\n        result += item\n    return result\n", "def total(items):\n    return sum(items)\n", ()),
]


class DemoGitHub:
    def __init__(self, case: Case):
        self.case = case
        self.reviews = {}

    def pull_request(self, repo, number):
        return {"state": "open", "draft": False, "head": {"sha": self.case.revision, "repo": {"full_name": repo}}, "base": {"sha": "b" * 40}}

    def changed_files(self, *args):
        return [self.case.change]

    def context_files(self, *args):
        return {"validation.py": "def validate_name(value: str) -> str:\n    return value.strip()\n", "README.py": "def help_text():\n    return 'Use parameterized SQL for input'\n"}

    def existing_review_id(self, repo, number, job_id):
        return self.reviews.get(job_id)

    def publish(self, repo, number, head_sha, job_id, findings):
        self.reviews[job_id] = 1000 + number
        return self.reviews[job_id]

    def close(self):
        pass


def seed_case(engine, settings: Settings, case: Case, number: int) -> str:
    event = PullRequestEvent.model_validate({"action": "opened", "installation": {"id": 1}, "repository": {"id": 1, "full_name": "demo/python-sample"}, "pull_request": {"number": number, "head": {"sha": case.revision}, "base": {"sha": "b" * 40}}})
    job_id, _ = accept_delivery(engine, f"demo-{case.revision}-{number}", event)
    github = DemoGitHub(case)
    process_job(engine, settings, job_id, github_factory=lambda *_: github)
    return job_id


def demo_settings(database_url: str, use_model: bool = False) -> Settings:
    if use_model:
        load_dotenv()
        settings = Settings.from_env()
        if not settings.llm_model:
            raise RuntimeError("Set LLM_MODEL for model-backed evaluation")
        return replace(settings, database_url=database_url, publish_reviews=False)
    return Settings(webhook_secret="demo-local", database_url=database_url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default="sqlite:///./demo.db")
    parser.add_argument("--use-model", action="store_true")
    args = parser.parse_args()
    settings = demo_settings(args.database, args.use_model)
    engine = database_engine(settings)
    initialize_database(engine)
    for number, case in enumerate(CASES, 1):
        seed_case(engine, settings, case, number)
    engine.dispose()
    print(f"Seeded {len(CASES)} simulated reviews in the configured database")
    print("Start the API with DATABASE_URL set to the same database and a dashboard token.")


if __name__ == "__main__":
    main()
