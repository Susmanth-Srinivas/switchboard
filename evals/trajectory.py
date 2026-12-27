"""Check how the agents got to their answers, not only whether the answers are right.

  python -m evals.trajectory runs/verifier-dev

This reads a finished run. It calls no model and costs nothing.

Two parts:

    Path       did the SQL agent look at a table before it queried, and test what it handed in?
    Verifier   was each verdict right, and did the retries help or hurt?
"""

import argparse
import json
from pathlib import Path


def looked_before_querying(calls):
    """The schema came before the first query. ADK calls this kind of check IN_ORDER."""
    names = [call["name"] for call in calls if call["ok"]]
    if "run_sql" not in names:
        return False
    return "get_schema" in names[: names.index("run_sql")]


def answer_was_tested(record):
    """The final query is one that the agent ran without an error."""
    return any(
        call["ok"] and call["name"] == "run_sql" and call["args"]["sql"].strip() == record["sql"]
        for call in record["trajectory"]
    )


def path_report(records):
    return {
        "looked_before_querying": sum(looked_before_querying(r["trajectory"]) for r in records),
        "answer_was_tested": sum(answer_was_tested(r) for r in records),
    }


def verifier_report(records):
    attempts = [attempt for record in records for attempt in record["attempts"]]
    retried = [record for record in records if record["verifier_retries"]]

    def count(correct, passed):
        return sum(a["correct"] == correct and a["passed"] == passed for a in attempts)

    def outcome(before, after):
        return sum(r["attempts"][0]["correct"] == before and r["correct"] == after for r in retried)

    return {
        "verdicts": len(attempts),
        "right_query_passed": count(correct=True, passed=True),
        "right_query_sent_back": count(correct=True, passed=False),
        "wrong_query_passed": count(correct=False, passed=True),
        "wrong_query_sent_back": count(correct=False, passed=False),
        "questions_retried": len(retried),
        "retry_fixed_it": outcome(before=False, after=True),
        "retry_broke_it": outcome(before=True, after=False),
        "first_queries_correct": sum(r["attempts"][0]["correct"] for r in records if r["attempts"]),
        "final_queries_correct": sum(r["correct"] for r in records),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir", type=Path)
    args = parser.parse_args()
    lines = (args.run_dir / "results.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    report = {"questions": len(records), "path": path_report(records)}
    if any(record.get("attempts") for record in records):  # older runs have no verifier
        report["verifier"] = verifier_report(records)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
