"""Evaluate precision, recall, clean-case false positive rate and measured cost."""

import argparse
import json
import math
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory

from sqlalchemy.orm import Session

from app.database import database_engine, initialize_database
from app.demo import CASES, demo_settings, seed_case
from app.jobs import stored_findings
from app.models import ReviewJob


def evaluate(use_model: bool = False) -> dict:
    with TemporaryDirectory() as directory:
        database = "sqlite:///" + (Path(directory) / "eval.db").as_posix()
        settings = demo_settings(database, use_model)
        engine = database_engine(settings)
        initialize_database(engine)
        results = []
        try:
            for number, case in enumerate(CASES, 1):
                job_id = seed_case(engine, settings, case, number)
                findings = stored_findings(engine, job_id)
                observed = {finding.line for finding in findings if finding.path == case.path and finding.category == "security"}
                expected = set(case.expected)
                tp = len(observed & expected)
                fp = len(findings) - tp
                fn = len(expected - observed)
                with Session(engine) as session:
                    job = session.get(ReviewJob, job_id)
                    results.append({"case": case.name, "status": job.status, "expected_lines": sorted(expected), "found_lines": sorted(observed), "tp": tp, "fp": fp, "fn": fn, "input_tokens": job.input_tokens, "output_tokens": job.output_tokens, "embedding_tokens": job.embedding_tokens, "cost_usd": job.cost, "latency_ms": job.duration_ms})
        finally:
            engine.dispose()
    tp, fp, fn = (sum(case[key] for case in results) for key in ("tp", "fp", "fn"))
    clean = [case for case in results if not case["expected_lines"]]
    latencies = sorted(case["latency_ms"] for case in results)
    return {
        "mode": "static-plus-model" if use_model else "static",
        "case_count": len(results),
        "completed": sum(case["status"] == "completed" for case in results),
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "false_positive_rate_clean_prs": sum(case["fp"] > 0 for case in clean) / len(clean),
        "false_positives_per_pr": fp / len(results),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "total_cost_usd": sum(case["cost_usd"] for case in results),
        "average_cost_usd_per_pr": statistics.mean(case["cost_usd"] for case in results),
        "median_latency_ms": statistics.median(latencies),
        "p95_latency_ms": latencies[math.ceil(len(latencies) * 0.95) - 1],
        "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-model", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = evaluate(args.use_model)
    output = json.dumps(result, indent=2)
    print(output)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    if result["completed"] != result["case_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
