# Switchboard

A multi agent system that answers plain English questions over BigQuery, scored on
[Spider 2.0 Lite](https://github.com/xlang-ai/Spider2).

Status: milestone 2. The single agent baseline and the LangGraph SQL agent have both run on the
dev split. This file only shows numbers from real runs.

## Dev results

All on the same 28 dev questions, run on 2026-12-27.

### LangGraph SQL agent against the baseline

Both use `gemini-3.5-flash-lite` with the same turn limit.

| Metric | Baseline | LangGraph, first run | LangGraph, current |
| --- | --- | --- | --- |
| Execution accuracy | 19 of 28, 67.9 percent | 20 of 28, 71.4 percent | 19 of 28, 67.9 percent |
| Final queries that failed to run | 1 | 0 | 0 |
| Tool call accuracy | 96.9 percent | 94.6 percent | 95.3 percent |
| SQL errors per question | 0.25 | 0.14 | 0.32 |
| Cost per question | $0.026 | $0.025 | $0.023 |
| Latency p50 | 21 s | 19 s | 20 s |
| Latency p95 | 32 s | 34 s | 48 s |
| GiB scanned per question | 2.43 | 2.69 | 2.26 |

The accuracy is the same as the baseline. Five questions changed between the two LangGraph runs,
two for the better and three for the worse, so a gap of one or two questions is noise.

Between the runs, only the tool descriptions changed. In the first run, 9 of the 13 failed tool
calls had a missing or misplaced project. In the current run, 2 of 11 did.

### Choice of model

The baseline with two models. Both runs used the same prompt, tools and turn limit.

| Metric | `gemini-3.5-flash-lite` | `gemini-3.8-flash` |
| --- | --- | --- |
| Execution accuracy | 19 of 28, 67.9 percent | 27 of 28, 96.4 percent |
| Tool call accuracy | 96.9 percent | 97.3 percent |
| SQL errors per question | 0.25 | 0.25 |
| Cost per question | $0.026 | $0.115 |
| Latency p50 | 21 s | 72 s |
| Latency p95 | 32 s | 162 s |
| GiB scanned per question | 2.43 | 2.95 |

Every agent from here on uses Flash-Lite. The larger model leaves almost no room to measure
what a planner and a verifier add. Its score stays here as a reference point.

These are dev numbers. The turn limit and the last turn rule were changed after seeing three of
these questions. The test split has not been run. With 28 questions, one question is worth 3.6
points, so small differences mean little.

## How it fits together

| File | What it does |
| --- | --- |
| `switchboard/sql_agent.py` | The SQL agent as a LangGraph graph with three nodes. |
| `tools.yaml` | MCP Toolbox config. The agent's three tools and their safety limits. |
| `switchboard/warehouse.py` | BigQuery for the baseline and the scorer. Same limits. |
| `switchboard/baseline.py` | One Gemini agent with three tools and no verifier. |
| `switchboard/config.py` | Model, limits and list prices. |
| `evals/benchmark.py` | Downloads the benchmark at a fixed commit. |
| `evals/check_references.py` | Drops questions whose reference query no longer works. |
| `evals/make_split.py` | Picks dev and test, with no shared datasets. |
| `evals/scorer.py` | The official scoring rules. |
| `evals/run.py` | Runs an agent on a split and saves every question. |

Start with [docs/setup.md](docs/setup.md). Run the tests with `uv run pytest`.

## The SQL agent

```mermaid
flowchart LR
    start((question)) --> call_model
    call_model -- asks for tools --> run_tools --> call_model
    call_model -- final SQL --> check_sql
    check_sql -- it fails --> call_model
    check_sql -- it runs --> done((answer))
    run_tools -. MCP .-> toolbox[MCP Toolbox] --> bigquery[(BigQuery)]
    check_sql -. MCP .-> toolbox
```

The agent has no BigQuery client. It reaches BigQuery only through the
[MCP Toolbox](https://github.com/googleapis/mcp-toolbox) server, which dry runs each query,
refuses anything but SELECT and caps the bytes at 20 GiB.

What differs from the baseline:

- `check_sql` never hands in a final query that has not run, unless the turns are used up.
- Toolbox has no free way to read sample rows, so `get_schema` shows none. The agent has to query
  for sample values.
- Toolbox does not report bytes scanned. The harness measures them afterwards with a free dry run.
- Toolbox hides the reason when BigQuery denies access, so the agent gets a general message.

The model, the turn limit and the number of rows shown are the same.

## Metrics

| Metric | Meaning |
| --- | --- |
| Execution accuracy | Share of questions whose result table matches a gold answer. |
| Tool call accuracy | Share of tool calls that were valid and did not return an error. |
| Retries per question | Times the verifier sent an answer back. Always 0 for the baseline. |
| SQL errors per question | Times the agent's own test queries failed. |
| Cost per question | Gemini tokens plus bytes scanned, at list price with no free tier. |
| Latency | Seconds from the question to the final result, p50 and p95. |
| GiB scanned per question | Dry run estimate for every query, cached or not. |

## Known limits

- Only questions with a public reference query are used, which is 142 of the 205 BigQuery tasks.
- Questions whose reference query scans over 20 GiB are dropped, so the sample leans toward
  smaller data. Scores here are not comparable to the full Spider 2.0 Lite leaderboard.
- A question is kept only if its reference query still gives the gold answer today. On
  2026-12-26 that was 77 of 142. Some dropped questions may still have a correct gold answer,
  so the kept set may be a little easier than the full benchmark.
- The benchmark's questions and many of its answers are public, so the model may have seen them
  in training. We cannot measure how much that helps.
- If an outage stops a question halfway, what it had spent so far is not counted.
