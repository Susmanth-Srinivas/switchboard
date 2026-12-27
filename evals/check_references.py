"""Check that the benchmark's own reference queries still work on today's data.

Public datasets change over time. If the reference query no longer gives the
gold answer, no agent can be scored fairly on that question, so we drop it.

  python -m evals.check_references              dry run only, free
  python -m evals.check_references --run        run them, cheapest first
"""

import argparse
import json

from evals.benchmark import DATA_DIR, load_tasks, reference_path
from evals.scorer import Scorer
from switchboard import config
from switchboard.warehouse import QueryError, Warehouse

CHECK_FILE = DATA_DIR / "reference_check.json"


def dry_run_all(warehouse, tasks):
    checks = {}
    for task_id in tasks:
        try:
            size = warehouse.dry_run(reference_path(task_id).read_text())
            checks[task_id] = {"status": "runs", "bytes": size}
        except QueryError as error:
            checks[task_id] = {"status": "refused", "detail": str(error)[:300]}
    return checks


def run_all(warehouse, checks, max_bytes):
    """Run the cheapest queries first, and stop before the total passes max_bytes."""
    scorer = Scorer()
    runnable = [task_id for task_id, check in checks.items() if check["status"] == "runs"]
    total = 0
    for task_id in sorted(runnable, key=lambda task_id: checks[task_id]["bytes"]):
        if total + checks[task_id]["bytes"] > max_bytes:
            print("Stopped at the total byte limit.")
            break
        total += checks[task_id]["bytes"]
        try:
            result = warehouse.run_select(reference_path(task_id).read_text())
            correct = scorer.is_correct(task_id, result.rows)
            checks[task_id]["status"] = "match" if correct else "mismatch"
        except QueryError as error:
            checks[task_id].update(status="failed", detail=str(error)[:300])
        print(task_id, checks[task_id]["status"], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--max-tib", type=float, default=0.3, help="total scan limit for --run")
    args = parser.parse_args()

    warehouse = Warehouse()
    checks = dry_run_all(warehouse, load_tasks())
    total = sum(check.get("bytes", 0) for check in checks.values())
    print(f"Running every allowed reference query would scan {total / config.TIB:.3f} TiB")
    if args.run:
        run_all(warehouse, checks, args.max_tib * config.TIB)

    CHECK_FILE.write_text(json.dumps(checks, indent=2) + "\n")
    statuses = [check["status"] for check in checks.values()]
    for status in sorted(set(statuses)):
        print(f"{status}: {statuses.count(status)}")


if __name__ == "__main__":
    main()
