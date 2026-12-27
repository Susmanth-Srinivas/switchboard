"""Test the verifier alone, on queries that earlier dev runs already scored.

  python -m evals.replay_verifier --name first-prompt

A full run gives the verifier only 28 queries, and the SQL agent writes new ones each time. Here it
judges the same few hundred saved queries every time, so two versions of it can be compared.

The first run fetches the rows of each query through Toolbox and saves them in runs/replay/. After
that, only Gemini is needed. The verifier runs inside this script, without its A2A server.
"""

import argparse
import asyncio
import json
import time
from pathlib import Path

from evals.benchmark import SPLIT_FILE, load_tasks
from switchboard import config
from switchboard.adk_model import build_gemini
from switchboard.agent_run import AgentRun, ToolCall
from switchboard.baseline import add_usage, build_prompt
from switchboard.planner import run_agent
from switchboard.sql_agent import SqlAgent
from switchboard.verifier import THINKING_LEVEL, Verdict, build_request, build_verifier

REPLAY_DIR = Path("runs/replay")
PARALLEL = 8


def collect_queries(results_files, task_ids):
    """Every different query from the given runs, and whether it was correct."""
    queries = {}
    for path in results_files:
        for line in path.read_text().splitlines():
            record = json.loads(line)
            for attempt in record.get("attempts") or [record]:
                if record["id"] in task_ids and attempt["sql"]:
                    queries[record["id"], attempt["sql"]] = attempt["correct"]
    return [{"id": i, "sql": sql, "correct": right} for (i, sql), right in queries.items()]


async def in_parallel(function, items):
    """Run an async function on every item, a few at a time. Keeps the order."""
    slots = asyncio.Semaphore(PARALLEL)

    async def work(item):
        async with slots:
            return await function(item)

    return await asyncio.gather(*[work(item) for item in items])


async def fetch_rows(agent, queries):
    """Run each query the way the SQL agent does, so the verifier sees the same text."""

    async def fetch(query):
        ok, text = await agent.call_tool("run_sql", {"sql": query["sql"]})
        return {**query, "ok": ok, "text": text}

    return await in_parallel(fetch, queries)


async def judge_all(cases, thinking, model):
    tasks = load_tasks()
    verifier = build_verifier(build_gemini(model), thinking)

    async def judge(case):
        task = tasks[case["id"]]
        run = AgentRun(sql=case["sql"], result=case["text"] if case["ok"] else None)
        run.tool_calls = [ToolCall("run_sql", {}, case["ok"], None if case["ok"] else case["text"])]
        prompt = build_prompt(task.question, task.datasets, task.notes)
        start = time.perf_counter()
        try:
            events = await run_agent(verifier, build_request(prompt, run))
            verdict = Verdict.model_validate_json(events[-1].content.parts[-1].text)
        except Exception as error:  # an outage is not a verdict
            print(f"{case['id']} not judged: {type(error).__name__}: {error}", flush=True)
            return None
        spent = AgentRun()
        add_usage(spent, events[-1].usage_metadata)
        return {
            **case,
            **verdict.model_dump(),
            "seconds": time.perf_counter() - start,
            "cost_usd": config.model_cost(
                model, spent.input_tokens, spent.cached_tokens, spent.output_tokens
            ),
        }

    return [verdict for verdict in await in_parallel(judge, cases) if verdict]


def summarize_verdicts(verdicts):
    right = [v for v in verdicts if v["correct"]]
    wrong = [v for v in verdicts if not v["correct"]]
    return {
        "right_queries": len(right),
        "right_sent_back": sum(not v["passed"] for v in right),
        "wrong_queries": len(wrong),
        "wrong_sent_back": sum(not v["passed"] for v in wrong),
        "seconds_per_check": sum(v["seconds"] for v in verdicts) / len(verdicts),
        "cost_per_check_usd": sum(v["cost_usd"] for v in verdicts) / len(verdicts),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True, help="file name under runs/replay/")
    parser.add_argument("--thinking", default=THINKING_LEVEL, help="minimal, low, medium or high")
    parser.add_argument("--model", default=config.MODEL, help="to try a stronger reviewer")
    args = parser.parse_args()

    REPLAY_DIR.mkdir(parents=True, exist_ok=True)
    cases_file = REPLAY_DIR / "cases.json"
    if not cases_file.exists():
        dev = json.loads(SPLIT_FILE.read_text())["dev"]
        queries = collect_queries(sorted(Path("runs").glob("*-dev*/results.jsonl")), dev)
        # The agent is made here, outside asyncio.run, because it starts its own event loop
        # to load the tools.
        cases = asyncio.run(fetch_rows(SqlAgent(), queries))
        cases_file.write_text(json.dumps(cases, indent=2))
    cases = json.loads(cases_file.read_text())

    verdicts = asyncio.run(judge_all(cases, args.thinking, args.model))
    if not verdicts:
        raise SystemExit("No query was judged.")
    lines = [json.dumps(verdict) + "\n" for verdict in verdicts]
    (REPLAY_DIR / f"{args.name}.jsonl").write_text("".join(lines))
    print(args.name, json.dumps(summarize_verdicts(verdicts), indent=2))


if __name__ == "__main__":
    main()
