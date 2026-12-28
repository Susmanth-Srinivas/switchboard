# Switchboard

A multi agent system that answers plain English questions over BigQuery, scored on
[Spider 2.0 Lite](https://github.com/xlang-ai/Spider2).

```mermaid
flowchart LR
    user((question)) --> planner[Planner, ADK and Gemini]
    planner -- plan, A2A --> sql[SQL agent, LangGraph]
    sql -- MCP --> toolbox[MCP Toolbox] --> bigquery[(BigQuery)]
    sql -- query and rows, A2A --> planner
    planner -- query and rows, A2A --> verifier[Verifier, ADK]
    verifier -- verdict, up to 2 retries --> planner
    planner --> done((answer))
```

An ADK planner calls a LangGraph SQL agent and an ADK verifier over A2A. The SQL agent reaches
BigQuery through MCP. The agents run on one machine or as three Cloud Run services, each with its
own identity. This file only shows numbers from real runs.

| Part | Built with |
| --- | --- |
| Agents | Google ADK, LangGraph, Gemini |
| Between agents | A2A protocol, IAM identity tokens |
| Tools | MCP Toolbox for Databases, BigQuery |
| Cloud | Cloud Run, Terraform, Cloud Trace with OpenTelemetry |
| CI | GitHub Actions with Workload Identity Federation, eval gate before deploy |
| Evals | Spider 2.0 Lite, official scoring rules, trajectory evals |

## Test results

The final run, on 2026-12-28. Each column is one run over the 49 held out test questions with the
code at commit `df2e417`. Nothing was tuned on these questions, and no run was repeated. One change
came after this run and was measured on dev only: the verifier now also sees the columns of the
tables. See [docs/dev-results.md](docs/dev-results.md).

| Metric | Single agent baseline | Full system with verifier |
| --- | --- | --- |
| Execution accuracy | 42 of 49, 85.7 percent | 43 of 49, 87.8 percent |
| 95 percent interval | 73 to 93 percent | 76 to 94 percent |
| First queries that were correct | n/a | 38 |
| Retries that fixed the answer | n/a | 5 |
| Retries that broke the answer | n/a | 0 |
| Retries per question | 0 | 0.18 |
| Tool call accuracy | 96.2 percent | 95.5 percent |
| SQL errors per question | 0.27 | 0.29 |
| Cost per question | $0.034 | $0.042 |
| Latency p50 | 18 s | 25 s |
| Latency p95 | 109 s | 91 s |
| GiB scanned per question | 3.70 | 3.90 |

The baseline is one `gemini-3.5-flash-lite` agent with one prompt. The full system is the planner
and the SQL agent on the same model, plus the verifier on `gemini-3.8-flash`.

How to read it:

- **The system and the baseline are level.** One question apart on 49 is noise. Three questions
  were wrong in both, four only in the baseline and three only in the system.
- **The verifier did its job.** Inside the system run, 38 first queries were correct and 43 final
  ones. It judged 14 wrong queries and sent 9 back. It passed all 43 right ones. Of the 6 questions
  it sent back, 5 ended correct and none got worse.
- **It did not lift the system above the baseline.** The system's first queries scored 38, below the
  baseline's 42. These are two different agents with one run each, so part of that gap may be
  noise. Still, on these questions the verifier made up the gap and added nothing on top.
- **Why the first queries may trail.** Question by question, the baseline alone was right in 5
  and the system's first query alone in 1. A fair coin gives a split like that about one time in
  five. In 3 of the 5, the planner's plan named a table it had not seen or dropped a detail of the
  question. This was read off the test questions after the run, so nothing was tuned with it.
- **The price of the extra agents** is $0.008 per question, 24 percent more, and 7 seconds at the
  median.
- **Every answer was tested.** In all 49 questions the SQL agent read a schema before its first
  query and handed in a query that it had run.
- **Test turned out easier than dev.** The baseline scored 67.9 percent on dev and 85.7 percent
  here. The split is by dataset, so the two sets hold different databases. Compare columns within a
  table, not dev against test.

The steps that led here, with every dev run, are in [docs/dev-results.md](docs/dev-results.md).

## How it fits together

| File | What it does |
| --- | --- |
| `switchboard/planner.py` | The ADK planner. Calls the SQL agent over A2A. |
| `switchboard/verifier.py` | The ADK verifier, its verdict format and its A2A server. |
| `switchboard/sql_agent_server.py` | The SQL agent's A2A server and agent card. |
| `switchboard/sql_agent.py` | The SQL agent as a LangGraph graph with three nodes. |
| `switchboard/planner_server.py` | The planner's web server, the only one that people call. |
| `switchboard/identity.py` | Adds an identity token to calls between agents. |
| `switchboard/server.py` | Starts an agent's server and turns on tracing in the cloud. |
| `switchboard/run_log.py` | Writes one BigQuery row per question. |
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
| `evals/gate.py` | Five questions that must work before a deploy. |
| `docs/dev-results.md` | Every dev run, milestone by milestone. |
| `infra/` | Terraform. `base` stays, `services` is torn down every night. |
| `.github/workflows/` | Checks, deploy and teardown. |

Start with [docs/setup.md](docs/setup.md). To deploy, see
[docs/deploy.md](docs/deploy.md). Run the tests with `uv run pytest`.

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
- The verifier sees the question, the notes, the query, its rows, and the columns of the tables
  that the SQL agent read. The SQL agent sends those columns along with its answer. The verifier
  has no tools, which keeps it cheap. It also means that it cannot check a guess against the data.
- The verifier runs on `gemini-3.8-flash`, a stronger model than the agent it checks. A check is one
  short call, so the stronger model costs little there, and the long tool loop stays on Flash-Lite.
- So the SQL agent may disagree. It gets the feedback, checks it against the data, and can return
  the same query. That ends the loop.
- A2A tasks do not share memory. A retry sends the question, the rejected query, its rows and the
  feedback again.
- A retry that ends in a failing query never replaces one that ran.
- `--agent planner` still runs without the verifier, so both can be compared on the same code.

## On Google Cloud

```mermaid
flowchart LR
    user((question)) -- identity token --> planner[Planner]
    planner -- A2A, identity token --> sql
    planner -- A2A, identity token --> verifier[Verifier]
    subgraph service[SQL agent service]
        sql[SQL agent] -- localhost --> toolbox[MCP Toolbox]
    end
    toolbox --> data[(Public datasets)]
    planner --> log[(Run log)]
```

Each agent is its own Cloud Run service with its own service account:

| Account | Can call | BigQuery |
| --- | --- | --- |
| Planner | SQL agent, verifier, Gemini | Can add rows to the log table. Cannot run queries. |
| SQL agent | Gemini | Can run queries. Has no role on any dataset, so it only reads public data. |
| Verifier | Gemini | None |

Choices worth knowing:

- **Identity tokens.** The caller asks Google for a token made out to one service, and Cloud Run
  checks it before the request reaches the agent. There are no passwords or keys to store or leak.
- **Toolbox is not a service.** It is a tool of the SQL agent, so it runs as a second container
  in the same service, where nothing else can reach it.
- **One trace per question.** Every request carries the trace id, so Cloud Trace shows the
  planner, both agents and their Gemini calls as one tree. The reply and the log row have the id.
- **No stored key in GitHub.** GitHub signs a token that names the repository and branch, and
  Google trades it for a short login. Only `main` of this repository is accepted.
- **The eval gate runs as the read only account.** Only the deploy job gets the account that can
  change Cloud Run.
- **Deploys start by hand.** The gate and the services cost money, so a push only runs the free
  checks.

The system was deployed and tested on 2026-12-28. The Deploy workflow passed its eval gate with 5 of
5, the live planner answered questions through all three agents, and the services were torn down
again. This is the top of the trace of one live question, 45 spans in 10.2 seconds:

![Cloud Trace timeline of one question, from the planner into the SQL agent](docs/images/trace.png)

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
- Each test number comes from one run of 49 questions, so one question is worth 2 points. On dev,
  the same code moved by one or two questions between runs.
- On test the verifier could not see the tables yet, and it passed 5 of the 14 wrong queries it
  judged. It now sees column names and descriptions, but still not the data in them.
- The test scores were measured on one machine. The Cloud Run deployment was proven with the eval
  gate and live questions, not with a full benchmark run.

## License

[MIT](LICENSE)
