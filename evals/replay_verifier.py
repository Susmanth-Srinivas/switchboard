"""Test the verifier alone, on queries that earlier dev runs already scored.

  python -m evals.replay_verifier --name first-prompt

A full run gives the verifier only 28 queries, and the SQL agent writes new ones each time. Here it
judges the same few hundred saved queries every time, so two versions of it can be compared.

The first run fetches the rows of each query through Toolbox and saves them in runs/replay/, with
the columns of the tables that the SQL agent read before it wrote the query. After that, only
Gemini is needed. The verifier runs inside this script, without its A2A server.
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
from switchboard.baseline import build_prompt, usage_cost
from switchboard.planner import run_agent
from switchboard.sql_agent import SqlAgent, column_text, table_name
from switchboard.verifier import Verdict, build_request, build_verifier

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


def collect_tables(results_files):
    """For each saved query, the get_schema calls that its run made before handing it in."""
    looked_at = {}
    for path in results_files:
        for line in path.read_text().splitlines():
            record = json.loads(line)
            schema_calls = [c for c in record["trajectory"] if c["name"] == "get_schema"]
            calls = [toolbox_args(call["args"]) for call in schema_calls if call["ok"]]
            for attempt in record.get("attempts") or [record]:
                looked_at.setdefault((record["id"], attempt["sql"]), []).extend(calls)
    return looked_at


def toolbox_args(args):
    """The baseline names a table as project.dataset.table. Toolbox wants three arguments."""
    if "project" in args:
        return args
    project, dataset, table = args["table"].split(".")
    return {"project": project, "dataset": dataset, "table": table}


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


async def add_tables(agent, cases, looked_at):
    """Give each case the columns of its tables. Reading a schema is free."""
    wanted = {}  # by name, so that each table is read once
    for case in cases:
        for args in looked_at.get((case["id"], case["sql"]), []):
            wanted[table_name(args)] = args

    async def fetch(args):
        ok, text = await agent.call_tool("get_schema", args)
        return column_text(text) if ok else None

    columns = dict(zip(wanted, await in_parallel(fetch, list(wanted.values())), strict=True))
    for case in cases:
        names = [table_name(args) for args in looked_at.get((case["id"], case["sql"]), [])]
        case["tables"] = {name: columns[name] for name in names if columns[name]}
    return cases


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
            request = build_request(prompt, run, case["tables"])
            events = await run_agent(verifier, request)
            verdict = Verdict.model_validate_json(events[-1].content.parts[-1].text)
        except Exception as error:  # an outage is not a verdict
            print(f"{case['id']} not judged: {type(error).__name__}: {error}", flush=True)
            return None
        return {
            **case,
            **verdict.model_dump(),
            "seconds": time.perf_counter() - start,
            "cost_usd": usage_cost(model, events[-1].usage_metadata),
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
    parser.add_argument("--thinking", default=config.VERIFIER_THINKING, help="low, medium or high")
    parser.add_argument("--model", default=config.VERIFIER_MODEL)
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
    if "tables" not in cases[0]:  # saved before the verifier could see the tables
        looked_at = collect_tables(sorted(Path("runs").glob("*-dev*/results.jsonl")))
        cases = asyncio.run(add_tables(SqlAgent(), cases, looked_at))
        cases_file.write_text(json.dumps(cases, indent=2))

    verdicts = asyncio.run(judge_all(cases, args.thinking, args.model))
    if not verdicts:
        raise SystemExit("No query was judged.")
    lines = [json.dumps(verdict) + "\n" for verdict in verdicts]
    (REPLAY_DIR / f"{args.name}.jsonl").write_text("".join(lines))
    print(args.name, json.dumps(summarize_verdicts(verdicts), indent=2))


if __name__ == "__main__":
    main()
