"""Turn the per question records of a run into the summary metrics."""

import pandas as pd


def summarize(records):
    frame = pd.DataFrame(records)
    tool_calls = frame["tool_calls"].sum()
    return {
        "questions": len(frame),
        "execution_accuracy": frame["correct"].mean(),
        # Share of tool calls that were valid and returned a result, not an error.
        "tool_call_accuracy": frame["tool_calls_ok"].sum() / tool_calls if tool_calls else None,
        "verifier_retries_per_question": frame["verifier_retries"].mean(),
        "sql_errors_per_question": frame["sql_errors"].mean(),
        "cost_per_question_usd": frame["cost_usd"].mean(),
        "latency_p50_seconds": frame["latency_seconds"].quantile(0.50),
        "latency_p95_seconds": frame["latency_seconds"].quantile(0.95),
        "gib_scanned_per_question": frame["bytes_scanned"].mean() / 1024**3,
    }
