"""Pure diff parsing and conservative Python static analysis."""

import ast
from dataclasses import dataclass
import hashlib
import re

from pydantic import BaseModel, Field
from typing import Literal


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass(frozen=True)
class ChangedFile:
    path: str
    status: str
    patch: str
    content: str = ""

    @property
    def added_lines(self) -> dict[int, str]:
        return parse_added_lines(self.patch)


def parse_added_lines(patch: str) -> dict[int, str]:
    lines = {}
    new_line = None
    for line in patch.splitlines():
        match = HUNK.match(line)
        if match:
            new_line = int(match.group(1))
        elif new_line is not None and line.startswith("+"):
            lines[new_line] = line[1:]
            new_line += 1
        elif new_line is not None and line.startswith(" "):
            new_line += 1
    return lines


class Candidate(BaseModel):
    path: str = Field(max_length=1024)
    line: int = Field(ge=1)
    category: Literal["security", "correctness", "reliability", "performance"]
    severity: Literal["critical", "high", "medium", "low"]
    title: str = Field(min_length=1, max_length=200)
    explanation: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(min_length=1, max_length=1000)
    evidence: str = Field(default="", max_length=500)
    confidence: float = Field(ge=0, le=1)
    source: Literal["static", "llm"] = "llm"

    @property
    def fingerprint(self) -> str:
        value = f"{self.path}:{self.line}:{self.category}:{self.title.lower()}"
        return hashlib.sha256(value.encode()).hexdigest()


def _qualified_name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_qualified_name(node.value)}.{node.attr}"
    return ""


def _dynamic_sql(node) -> bool:
    if isinstance(node, ast.JoinedStr):
        return any(isinstance(value, ast.FormattedValue) for value in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return not all(isinstance(part, ast.Constant) for part in (node.left, node.right))
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format"


def static_findings(file: ChangedFile) -> list[Candidate]:
    if not file.path.endswith(".py") or not file.content:
        return []
    try:
        tree = ast.parse(file.content)
    except (SyntaxError, ValueError):
        return []
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for imported in node.names:
                aliases[imported.asname or imported.name.split(".")[0]] = imported.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for imported in node.names:
                aliases[imported.asname or imported.name] = f"{node.module}.{imported.name}"

    findings = []
    added = file.added_lines
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        line = next((number for number in range(node.lineno, node.end_lineno + 1) if number in added), None)
        if line is None:
            continue
        name = _qualified_name(node.func)
        first, separator, rest = name.partition(".")
        name = aliases.get(first, first) + (separator + rest if separator else "")
        argument = node.args[0] if node.args else None
        issue = None
        if name in {"eval", "exec", "builtins.eval", "builtins.exec"} and argument is not None and not isinstance(argument, ast.Constant):
            issue = ("Dynamic code execution", "Dynamic input can be evaluated as arbitrary Python code.", "Replace eval/exec with an explicit parser or allowlisted operation.")
        elif name.rsplit(".", 1)[-1] in {"execute", "executemany"} and argument is not None and _dynamic_sql(argument):
            issue = ("Possible SQL injection", "SQL text is assembled dynamically before it reaches the database driver.", "Pass user-controlled values as bound parameters instead of interpolating SQL.")
        elif name.startswith("subprocess.") and argument is not None and not isinstance(argument, ast.Constant):
            if any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True for keyword in node.keywords):
                issue = ("Shell command injection risk", "A dynamically constructed command is passed through a shell.", "Use an argument list with shell=False and validate input.")
        if issue:
            title, explanation, suggestion = issue
            findings.append(Candidate(path=file.path, line=line, category="security", severity="high", title=title, explanation=explanation, suggestion=suggestion, confidence=0.90, source="static"))
    return findings


def validated_findings(candidates: list[Candidate], files: list[ChangedFile], limit: int) -> list[Candidate]:
    if limit <= 0:
        return []
    allowed = {file.path: file.added_lines for file in files}
    rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    candidates = sorted(candidates, key=lambda item: (rank[item.severity], item.source == "static", item.confidence), reverse=True)
    findings = []
    seen = set()
    for candidate in candidates:
        identity = (candidate.path, candidate.line, candidate.category)
        if candidate.confidence < 0.75 or candidate.line not in allowed.get(candidate.path, {}) or identity in seen:
            continue
        changed_text = allowed[candidate.path][candidate.line].strip()
        if candidate.source == "llm" and (not candidate.evidence.strip() or candidate.evidence.strip() not in changed_text):
            continue
        seen.add(identity)
        findings.append(candidate.model_copy(update={"evidence": candidate.evidence or changed_text[:500]}))
        if len(findings) >= limit:
            break
    return findings
