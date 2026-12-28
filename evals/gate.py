"""A small check before a deploy: does the whole system still answer easy questions?

  python -m evals.gate

It runs five dev questions through all three agents, with real Gemini and BigQuery calls. The
system got these right in all nine dev runs so far, so two misses mean that something broke.
This is not a score. Use evals/run.py on all of dev for that.
"""

import json
import tempfile
from pathlib import Path

from evals.benchmark import load_tasks
from evals.run import run_all
from evals.scorer import Scorer
from switchboard import config
from switchboard.planner import PlannerAgent
from switchboard.warehouse import Warehouse

QUESTIONS = ["bq077", "bq269", "bq280", "bq396", "ga003"]
MIN_CORRECT = 4  # models vary from run to run, so one miss is allowed
MAX_COST = 1.0  # USD


def passes(records):
    """A question that an outage stopped has no record, so it counts as a miss."""
    return sum(record["correct"] for record in records) >= MIN_CORRECT


def main():
    tasks = load_tasks()
    results_file = Path(tempfile.mkdtemp()) / "results.jsonl"
    records = run_all(
        [tasks[task_id] for task_id in QUESTIONS],
        PlannerAgent(verifier_url=config.VERIFIER_URL),
        Warehouse(),
        Scorer(),
        results_file,
        workers=len(QUESTIONS),
        max_cost=MAX_COST,
    )
    cost = sum(record["cost_usd"] for record in records)
    correct = sum(record["correct"] for record in records)
    print(json.dumps({"correct": correct, "of": len(QUESTIONS), "cost_usd": round(cost, 3)}))
    if not passes(records):
        raise SystemExit(f"Gate failed. At least {MIN_CORRECT} must be correct.")


if __name__ == "__main__":
    main()
