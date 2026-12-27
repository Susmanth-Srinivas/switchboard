# Switchboard

A multi agent system that answers plain English questions over BigQuery, scored on
[Spider 2.0 Lite](https://github.com/xlang-ai/Spider2).

Status: milestone 4. An ADK planner calls the LangGraph SQL agent and an ADK verifier over A2A, on
one machine. This file only shows numbers from real runs. The verifier has not been scored yet.

## Dev results

All on the same 28 dev questions, run on 2026-12-27.

### Planner and SQL agent over A2A

All agents use `gemini-3.5-flash-lite`. The cost and the tool calls cover both agents.

| Metric | SQL agent alone | Planner, first run | Planner, second run | Planner, current |
| --- | --- | --- | --- | --- |
| Execution accuracy | 19 of 28, 67.9 percent | 19 of 28, 67.9 percent | 20 of 28, 71.4 percent | 19 of 28, 67.9 percent |
| Final queries that failed to run | 0 | 0 | 0 | 0 |
| Questions delegated more than once | n/a | 6 | 7 | 0 |
| Tool call accuracy | 95.3 percent | 97.1 percent | 94.9 percent | 95.9 percent |
| SQL errors per question | 0.32 | 0.11 | 0.29 | 0.18 |
| Cost per question | $0.023 | $0.032 | $0.037 | $0.026 |
| Latency p50 | 20 s | 24 s | 23 s | 23 s |
| Latency p95 | 48 s | 76 s | 91 s | 37 s |
| GiB scanned per question | 2.26 | 2.91 | 3.61 | 2.61 |

The planner does not raise accuracy. It adds about 3 seconds at the median and $0.003 per question.
What it brings is the structure that the verifier needs: an agent that can delegate and get control
back.

In the first two runs the planner asked again when the SQL agent ran out of turns and handed in a
query it had not tested. Now the SQL agent always runs its final query, and code blocks a second
call once there is a query. The p95 rests on one or two slow questions, so it moves a lot.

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

These are dev numbers. The turn limit, the last turn rule and the planner's rules were changed after
seeing results on these questions. The test split has not been run. With 28 questions, one question is worth 3.6
points, so small differences mean little.

## How it fits together

| File | What it does |
| --- | --- |
| `switchboard/planner.py` | The ADK planner. Calls the SQL agent over A2A. |
| `switchboard/verifier.py` | The ADK verifier, its verdict format and its A2A server. |
| `switchboard/sql_agent_server.py` | The SQL agent's A2A server and agent card. |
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
| `evals/trajectory.py` | Checks the path to the answers and grades the verifier. |
| `evals/replay_verifier.py` | Tests the verifier alone on queries that earlier runs scored. |

Start with [docs/setup.md](docs/setup.md). Run the tests with `uv run pytest`.

## The planner and A2A

```mermaid
flowchart LR
    user((question)) --> planner[Planner, ADK]
    planner -- question and plan, A2A --> sql[SQL agent, LangGraph]
    sql -- query and rows, A2A --> planner
    sql -. MCP .-> toolbox[MCP Toolbox] --> bigquery[(BigQuery)]
    planner --> done((answer))
```

The two agents are separate programs in different frameworks. All they share is the A2A protocol
over HTTP.

1. On startup the planner downloads the SQL agent's card from `/.well-known/agent-card.json`. The
   description and skills on the card become the tool description its model reads.
2. For each question the model writes a short plan and calls the SQL agent.
3. The A2A message holds the user's exact question, then the plan. Code adds the question, not the
   model, so no detail gets lost in a rewrite.
4. The SQL agent answers with a finished task. Its artifact has text for the planner's model, and
   data with the SQL, tool calls and tokens for the harness.
5. The planner answers in plain English. The harness scores the SQL agent's query as it was sent.

Choices worth knowing:

- The remote agent is a tool of the planner, not a sub agent. A sub agent would take over the
  conversation, and the planner has to get control back to check or retry.
- Code refuses a plan that contains SQL. In a three question trial on dev, the planner wrote
  SQL for two of them without seeing the tables, and the SQL agent tested that instead of exploring.
- Once there is a query, code blocks a second call, so the planner has to answer. It gets four model
  calls at most.
- If the SQL agent has an outage, the task is marked failed and the question is not scored.

## The verifier and the retry loop

```mermaid
flowchart LR
    sql[SQL agent] -- query and rows --> verifier[Verifier, ADK]
    verifier -- passed --> planner[Planner answers]
    verifier -- mistake found, up to 2 times --> sql
```

The verifier is an ADK agent behind its own A2A server. For each query it makes one model call and
returns a verdict in a fixed JSON shape: its reasoning, passed or not, and what to fix.

Choices worth knowing:

- The model judges, code runs the loop. `check_answer` in `planner.py` counts the retries, so a
  model cannot skip the check or go past two.
- The verifier sees the question, the notes, the query and the rows, but not the tables. It has no
  tools, which keeps it cheap. It also means that it cannot check a guess against the data.
- So the SQL agent may disagree. It gets the feedback, checks it against the data, and can return
  the same query. That ends the loop.
- A2A tasks do not share memory. A retry sends the question, the rejected query, its rows and the
  feedback again.
- A retry that ends in a failing query never replaces one that ran.
- `--agent planner` still runs without the verifier, so both can be compared on the same code.

## Trajectory evals

Execution accuracy only looks at the end. `evals/trajectory.py` reads a finished run and looks at
the path. It calls no model.

| Check | Meaning |
| --- | --- |
| Looked before querying | A schema was read before the first query. |
| Answer was tested | The final query is exactly one that the agent ran without an error. |
| Right or wrong query, passed or sent back | Every verdict against the real score of that query. |
| Retry fixed it, retry broke it | Whether the final query scored better or worse than the first. |

The verifier table needs the gold answers, so only the harness makes it. No agent sees it.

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

- `check_sql` runs every final query. If it fails, the model has to fix it, as long as it has
  turns left.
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
