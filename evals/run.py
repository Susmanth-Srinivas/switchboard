"""Run an agent on a split and score it.

  python -m evals.run --name baseline-dev --split dev --limit 3
  python -m evals.run --name baseline-dev --split dev
  python -m evals.run --name langgraph-dev --split dev --agent langgraph
  python -m evals.run --name planner-dev --split dev --agent planner
  python -m evals.run --name verifier-dev --split dev --agent verifier

Each finished question is saved right away. Running the same command again skips
finished questions and retries the ones that failed for outside reasons.
"""

import argparse
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from evals.benchmark import SPLIT_FILE, load_tasks
from evals.metrics import summarize
from evals.scorer import Scorer
from switchboard import config
from switchboard.baseline import MAX_MODEL_CALLS, BaselineAgent
from switchboard.planner import PlannerAgent
from switchboard.sql_agent import SqlAgent
from switchboard.warehouse import QueryError, Warehouse

AGENTS = ["baseline", "langgraph", "planner", "verifier"]


def evaluate(task, agent, warehouse, scorer):
    """Run one question. The agent never sees the gold answer."""
    start = time.perf_counter()
    run = agent.answer(task.question, task.datasets, task.notes)

    correct = False
    final_error = None
    final_bytes = 0
    if run.sql is None:
        final_error = "The agent gave no final SQL."
    else:
        try:
            result = warehouse.run_select(run.sql)
            final_bytes = result.bytes_scanned
        except QueryError as error:
            final_error = str(error)
    latency = time.perf_counter() - start
    measure_bytes(run, warehouse)

    if final_error is None:
        correct = scorer.is_correct(task.id, result.rows)

    bytes_scanned = final_bytes + sum(call.bytes_scanned for call in run.tool_calls)
    model_usd = run.verifier_usd + config.model_cost(
        agent.model, run.input_tokens, run.cached_tokens, run.output_tokens
    )
    return {
        "id": task.id,
        "database": task.database,
        "correct": correct,
        "final_error": final_error,
        "sql": run.sql,
        "plans": run.plans,
        "final_reply": run.final_reply,
        "finish_reason": run.finish_reason,
        "latency_seconds": latency,
        "cost_usd": model_usd + config.query_cost(bytes_scanned),
        "bytes_scanned": bytes_scanned,
        "model_calls": run.model_calls,
        "input_tokens": run.input_tokens,
        "cached_tokens": run.cached_tokens,
        "output_tokens": run.output_tokens,
        "verifier_retries": run.verifier_retries,
        "verifier_usd": run.verifier_usd,
        "attempts": [
            {**asdict(attempt), "correct": is_correct(attempt.sql, task, warehouse, scorer)}
            for attempt in run.attempts
        ],
        "tool_calls": len(run.tool_calls),
        "tool_calls_ok": sum(call.ok for call in run.tool_calls),
        "sql_errors": sum(call.name == "run_sql" and not call.ok for call in run.tool_calls),
        "trajectory": [asdict(call) for call in run.tool_calls],
    }


def is_correct(sql, task, warehouse, scorer):
    """Score one attempt, to see if the verifier was right about it.

    This is for the trajectory report only. It is not part of the cost or the latency, and no
    agent sees it.
    """
    try:
        return scorer.is_correct(task.id, warehouse.run_select(sql).rows)
    except QueryError:
        return False


def measure_bytes(run, warehouse):
    """Fill in the bytes of queries that went through MCP, which does not report them.

    A dry run is free and gives the same estimate the baseline records. It happens after the
    clock stops, so it does not add to the latency.
    """
    for call in run.tool_calls:
        ran = call.name == "run_sql" and call.ok and not call.args.get("dry_run")
        if ran and call.bytes_scanned == 0:
            call.bytes_scanned = warehouse.dry_run(call.args["sql"])


def run_all(tasks, agent, warehouse, scorer, results_file, workers, max_cost):
    """Evaluate the tasks that are not in results_file yet. Returns all records."""
    records = []
    if results_file.exists():
        records = [json.loads(line) for line in results_file.read_text().splitlines()]
    done = {record["id"] for record in records}
    lock = threading.Lock()

    def work(task):
        with lock:
            spent = sum(record["cost_usd"] for record in records)
        if spent >= max_cost:
            print(f"{task.id} skipped, the run reached its cost limit", flush=True)
            return
        try:
            record = evaluate(task, agent, warehouse, scorer)
        except Exception as error:  # an outage must not be scored as a wrong answer
            print(f"{task.id} not scored: {type(error).__name__}: {error}", flush=True)
            return
        with lock:
            records.append(record)
            with results_file.open("a") as file:
                file.write(json.dumps(record) + "\n")
        print(f"{task.id} {'correct' if record['correct'] else 'wrong'}", flush=True)

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, [task for task in tasks if task.id not in done]))
    return records


def check_settings(run_dir, settings):
    """Refuse to add results to a run that used different settings."""
    path = run_dir / "settings.json"
    if path.exists() and json.loads(path.read_text()) != settings:
        raise SystemExit(f"{run_dir} was made with other settings. Use a new --name.")
    path.write_text(json.dumps(settings, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True, help="folder name under runs/")
    parser.add_argument("--agent", choices=AGENTS, default="baseline")
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--final", action="store_true", help="needed for the test split")
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-cost", type=float, default=5.0, help="stop starting work, in USD")
    args = parser.parse_args()
    if args.split == "test" and not args.final:
        raise SystemExit("The test split is for the final run only. Add --final if this is it.")

    warehouse = Warehouse()
    if args.agent == "verifier":
        agent = PlannerAgent(verifier_url=config.VERIFIER_URL)
    elif args.agent == "planner":
        agent = PlannerAgent()
    elif args.agent == "langgraph":
        agent = SqlAgent()
    else:
        agent = BaselineAgent(warehouse)
    run_dir = Path("runs") / args.name
    run_dir.mkdir(parents=True, exist_ok=True)
    settings = {
        "agent": agent.name,
        "model": agent.model,
        "max_model_calls": MAX_MODEL_CALLS,
        "split": args.split,
        "max_bytes_billed": warehouse.max_bytes,
    }
    if args.agent == "verifier":
        settings["verifier_model"] = config.VERIFIER_MODEL
        settings["verifier_thinking"] = config.VERIFIER_THINKING
    check_settings(run_dir, settings)

    all_tasks = load_tasks()
    task_ids = json.loads(SPLIT_FILE.read_text())[args.split][: args.limit]
    records = run_all(
        [all_tasks[task_id] for task_id in task_ids],
        agent,
        warehouse,
        Scorer(),
        run_dir / "results.jsonl",
        args.workers,
        args.max_cost,
    )
    if not records:
        raise SystemExit("No question was scored.")
    summary = summarize(records)
    summary["questions_in_split"] = len(json.loads(SPLIT_FILE.read_text())[args.split])
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
