# Switchboard

A multi agent system that answers plain English questions over BigQuery, scored on
[Spider 2.0 Lite](https://github.com/xlang-ai/Spider2).

Status: milestone 1. The single agent baseline and the eval harness are built and have run on
the dev split. This file only shows numbers from real runs.

## Dev results

The single agent baseline on 28 dev questions, run on 2026-12-27. Both runs used the same prompt,
tools and turn limit.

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
| `switchboard/warehouse.py` | The only door to BigQuery. Dry run, SELECT only, byte cap. |
| `switchboard/baseline.py` | One Gemini agent with three tools and no verifier. |
| `switchboard/config.py` | Model, limits and list prices. |
| `evals/benchmark.py` | Downloads the benchmark at a fixed commit. |
| `evals/check_references.py` | Drops questions whose reference query no longer works. |
| `evals/make_split.py` | Picks dev and test, with no shared datasets. |
| `evals/scorer.py` | The official scoring rules. |
| `evals/run.py` | Runs an agent on a split and saves every question. |

Start with [docs/setup.md](docs/setup.md). Run the tests with `uv run pytest`.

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
