"""Revision-scoped repository chunking and hybrid lexical/semantic retrieval."""

import ast
from collections import Counter
from math import sqrt
from pathlib import PurePosixPath
import re

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.analysis import ChangedFile
from app.llm import ModelClient
from app.models import CodeChunk, ReviewJob


def _words(text: str) -> Counter:
    return Counter(word.lower() for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", text))


def cosine(left, right) -> float:
    denominator = sqrt(sum(value * value for value in left)) * sqrt(sum(value * value for value in right))
    return sum(a * b for a, b in zip(left, right)) / denominator if denominator and len(left) == len(right) else 0.0


def chunk_source(path: str, source: str) -> list[dict]:
    lines = source.splitlines()
    symbols = {}
    if path.endswith(".py"):
        try:
            tree = ast.parse(source)
            symbols = {node.lineno: node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        except SyntaxError:
            pass
    starts = sorted({1, *symbols.keys()})
    chunks = []
    for index, start in enumerate(starts):
        end = starts[index + 1] - 1 if index + 1 < len(starts) else len(lines)
        for current in range(start, end + 1, 45):
            last = min(current + 44, end)
            content = "\n".join(lines[current - 1:last]).strip()
            if content:
                chunks.append({"path": path, "symbol": symbols.get(start, PurePosixPath(path).stem), "start_line": current, "end_line": last, "content": content[:2500]})
    return chunks[:50]


def retrieve_context(engine: Engine, job: ReviewJob, changed: list[ChangedFile], context_files: dict[str, str], model: ModelClient, limit: int = 8) -> list[dict]:
    identity = {"installation_id": job.installation_id, "repository_id": job.repository_id, "revision": job.head_sha}
    sources = {**context_files, **{file.path: file.content for file in changed}}
    chunks = [chunk for path, source in sources.items() if source for chunk in chunk_source(path, source)]
    query = "\n".join(f"{file.path}\n{file.patch[:3000]}" for file in changed)[:12000]
    if not chunks or not query:
        return []

    # Restrict embedding work to the top lexical candidates, bounding per-PR costs.
    query_words = _words(query)
    for chunk in chunks:
        terms = _words(f"{chunk['path']} {chunk['symbol']} {chunk['content']}")
        common = query_words.keys() & terms.keys()
        chunk["lexical"] = sum(min(query_words[word], 5) * min(terms[word], 3) for word in common) / max(sqrt(sum(terms.values())), 1)
    chunks.sort(key=lambda chunk: chunk["lexical"], reverse=True)
    shortlist = chunks[:24]

    with Session(engine) as session:
        existing = {(row.path, row.start_line): row for row in session.scalars(select(CodeChunk).filter_by(**identity))}
    missing = []
    for chunk in shortlist:
        row = existing.get((chunk["path"], chunk["start_line"]))
        if model.settings.embedding_model and (row is None or row.embedding_model != model.settings.embedding_model or row.embedding is None):
            missing.append(chunk)
    if missing:
        vectors = model.embeddings([f"{chunk['path']} {chunk['content']}" for chunk in missing])
        for chunk, vector in zip(missing, vectors):
            chunk["embedding"] = vector
    query_vector = model.embeddings([query])[0] if model.settings.embedding_model else []
    with Session(engine) as session, session.begin():
        insert = sqlite_insert if engine.dialect.name == "sqlite" else postgres_insert
        for chunk in chunks:
            row = existing.get((chunk["path"], chunk["start_line"]))
            vector = chunk.get("embedding")
            if vector is None and row is not None and row.embedding_model == model.settings.embedding_model:
                vector = row.embedding
            if row is None or "embedding" in chunk:
                values = {**identity, **{key: chunk[key] for key in ("path", "symbol", "start_line", "end_line", "content")}, "embedding": vector, "embedding_model": model.settings.embedding_model or None}
                statement = insert(CodeChunk).values(**values)
                session.execute(statement.on_conflict_do_update(index_elements=["installation_id", "repository_id", "revision", "path", "start_line"], set_={"embedding": vector, "embedding_model": values["embedding_model"]}))
            chunk["semantic"] = cosine(query_vector, vector) if query_vector and vector is not None else 0.0

    lexical_rank = {id(chunk): index for index, chunk in enumerate(shortlist, 1)}
    semantic_rank = {id(chunk): index for index, chunk in enumerate(sorted(shortlist, key=lambda item: item["semantic"], reverse=True), 1)}
    shortlist.sort(key=lambda chunk: 1 / (60 + lexical_rank[id(chunk)]) + (1 / (60 + semantic_rank[id(chunk)]) if query_vector else 0), reverse=True)
    return [{key: chunk[key] for key in ("path", "symbol", "start_line", "end_line", "content")} for chunk in shortlist[:limit]]
