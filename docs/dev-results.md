# Dev results

How each part was built and measured, newest first. The final scores on held out questions are in
the [README](../README.md).

All on the same 28 dev questions, run on 2026-12-27.

## Verifier and retry loop

The planner and the SQL agent use `gemini-3.5-flash-lite` in every column. Only the verifier's
model changes. The cost covers all three agents.

| Metric | No verifier | Flash-Lite verifier | 3.8 Flash verifier, run 1 | 3.8 Flash verifier, run 2 |
| --- | --- | --- | --- | --- |
| Execution accuracy | 19 of 28, 67.9 percent | 20 of 28, 71.4 percent | 23 of 28, 82.1 percent | 22 of 28, 78.6 percent |
| First queries that were correct | 19 | 19 | 21 | 19 |
| Retries that fixed the answer | n/a | 1 | 2 | 3 |
| Retries that broke the answer | n/a | 0 | 0 | 0 |
| Retries per question | 0 | 0.04 | 0.21 | 0.21 |
| Tool call accuracy | 95.9 percent | 96.0 percent | 96.9 percent | 93.4 percent |
| SQL errors per question | 0.18 | 0.21 | 0.25 | 0.36 |
| Cost per question | $0.026 | $0.029 | $0.034 | $0.035 |
| Latency p50 | 23 s | 24 s | 31 s | 43 s |
| Latency p95 | 37 s | 120 s | 70 s | 186 s |
| GiB scanned per question | 2.61 | 2.64 | 2.41 | 2.70 |

With `gemini-3.8-flash` as the verifier, the system scored 23 and 22, against 19, 20 and 19 for
the three planner runs without one. The fairest measure of the verifier itself is the gap between
the first queries and the final ones in the same run: 2 more correct answers in run 1 and 3 more in
run 2. It costs about $0.008 more per question and adds 8 to 20 seconds at the median. A retry runs
the SQL agent again, so the slowest questions get much slower.

For comparison, `gemini-3.8-flash` as the single baseline agent scored 27 of 28 at $0.115 per
question. This system reaches 22 to 23 at about $0.035.

The Flash-Lite verifier passed all 8 wrong queries that ran. The one it sent back had failed to run.
To find out why, `evals/replay_verifier.py` gives the verifier alone the 225 different queries from
all earlier dev runs, 163 right and 62 wrong:

| Verifier | Wrong queries sent back | Right queries sent back | Cost per check | Seconds per check |
| --- | --- | --- | --- | --- |
| Flash-Lite, minimal thinking | 8 of 62 | 3 of 163 | $0.0010 | 1.2 |
| Flash-Lite, medium thinking | 12 of 62 | 9 of 163 | $0.0025 | 2.7 |
| Flash-Lite, high thinking | 13 of 62 | 11 of 163 | $0.0037 | 3.9 |
| 3.8 Flash, low thinking | 26 of 62 | 2 of 163 | $0.0051 | 3.6 |
| 3.8 Flash, medium thinking | 29 of 62 | 3 of 163 | $0.0090 | 8.6 |

More thinking did not help Flash-Lite: it caught a few more mistakes and raised as many false
alarms. The stronger model caught three times as many with fewer false alarms, so the verifier uses
it at low thinking. It still passes more than half of the wrong queries. Most of those differ from
a right one only in which column they use, and the verifier cannot see the tables.

In the two full runs together, the verifier gave 68 verdicts. It sent back 13 of 22 wrong queries
and 1 of 46 right ones.

## Planner and SQL agent over A2A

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

## LangGraph SQL agent against the baseline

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

## Choice of model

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

The planner and the SQL agent use Flash-Lite. The larger model leaves almost no room to measure
what a planner and a verifier add. Its score stays here as a reference point. Only the verifier
uses it, for one call per check.

These are dev numbers. The turn limit, the last turn rule, the planner's rules and the verifier's
model and thinking level were chosen after seeing results on these questions. With 28 questions,
one question is worth 3.6 points, so small differences mean little.
